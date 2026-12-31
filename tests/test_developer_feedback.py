"""Feedback request, exact envelope, SMTP failure and atomic rate tests."""
import io
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from app import create_app
from developer_feedback import (ACCOUNT_INTERVAL, ACCOUNT_LIMIT, SITE_LIMIT,
                                WINDOW_SECONDS, reserve_attempt)
from models import Account, Person, Tree, TreePermission, User, db
from feedback_mail_sink import feedback_sink

BASE = 'https://family.test'
URL = '/developer-feedback'
RECIPIENT = 'developer@example.invalid'
SECRET_NAMES = ('Synthetic Family Private', 'Synthetic Hidden Relative', 'fixture-contact@example.invalid')


@pytest.fixture
def setup(tmp_path):
    with feedback_sink() as sink:
        app = create_app(dict(TESTING=True, SECRET_KEY='feedback-test-fixture',
            SQLALCHEMY_DATABASE_URI='sqlite://', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
            MAIL_SERVER='127.0.0.1', MAIL_PORT=sink.server_address[1], MAIL_USE_TLS=False,
            MAIL_USE_SSL=False, MAIL_USERNAME=None, MAIL_PASSWORD=None, MAIL_TIMEOUT=3,
            MAIL_DEFAULT_SENDER='sender@example.invalid', MAIL_SUPPRESS_SEND=False,
            DEVELOPER_FEEDBACK_TO=RECIPIENT, DEVELOPER_FEEDBACK_RATE_FILE=str(tmp_path/'rate.sqlite3'),
            PUBLIC_BASE_URL=BASE, SITE_ADMIN_IDS=set(), MAIL_ADMIN_IDS=set(),
            UPLOAD_FOLDER=str(tmp_path/'uploads'), AUDIO_FOLDER=str(tmp_path/'audio'),
            DOCUMENT_FOLDER=str(tmp_path/'documents'), SESSION_COOKIE_SECURE=True,
            YANDEX_MAPS_API_KEY=None))
        with app.app_context():
            users = [
                User(id=9017, username='feedback-fixture-owner', email=SECRET_NAMES[2],
                     password_hash='unused', is_confirmed=True),
                User(id=9018, username='feedback-fixture-reader', email='reader@example.invalid',
                     password_hash='unused', is_confirmed=True),
                User(id=9019, username='feedback-fixture-blocked', password_hash='unused', is_confirmed=True),
                User(id=9020, username='feedback-fixture-pending', password_hash='unused', is_confirmed=False),
            ]
            for u in users:
                u.account = Account(verified_email=u.email, blocked=u.id == 9019)
            db.session.add_all(users); db.session.flush()
            tree = Tree(id=19017, name=SECRET_NAMES[0], user_id=9017)
            db.session.add(tree); db.session.flush()
            db.session.add_all([TreePermission(user_id=9017, tree_id=tree.id, role='owner'),
                TreePermission(user_id=9018, tree_id=tree.id, role='viewer'),
                Person(tree_id=tree.id, surname='Synthetic Hidden', name='Relative', gender='F')])
            db.session.commit()

        def client(uid=9017):
            c = app.test_client()
            with c.session_transaction(base_url=BASE) as sess:
                sess['_user_id'] = str(uid)
                sess['active_tree_id'] = 19017
            return c

        yield app, sink, client, tmp_path
        with app.app_context():
            db.engine.dispose()


def get_form(c):
    response = c.get(URL, base_url=BASE)
    assert response.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]
    return response, token


def send(c, token, subject='Ошибка', message='Проверка формы', **extra):
    return c.post(URL, data=dict(subject=subject, message=message, csrf_token=token, **extra),
                  base_url=BASE, headers={'Referer': BASE + URL})


def test_actual_smtp_acceptance_and_privacy(setup):
    app, sink, client, tmp = setup
    c = client(9018)  # viewer, not a tree owner or mail administrator
    form, token = get_form(c)
    assert 'Написать разработчику' in form.text
    assert RECIPIENT not in form.text
    # A Unicode, multi-line plain-text letter. Angle brackets in body stay literal.
    text = 'Проблема на экране.\n<пример>\nКонтакт: добровольный адрес'
    result = send(c, token, subject='Интерфейс', message=text)
    assert result.status_code == 303 and result.location == URL
    assert len(sink.messages) == 1
    sender, envelope, email = sink.messages[0]
    assert sender == b'FROM:<sender@example.invalid>'
    assert envelope == [b'TO:<developer@example.invalid>']
    assert email['To'] == RECIPIENT
    assert email['Subject'] == 'myTreeFamily · Обратная связь: Интерфейс'
    assert email.get_body(preferencelist=('plain',)).get_content().replace('\r\n', '\n').rstrip() == text
    assert email.get('Reply-To') is None and email.get('Cc') is None and email.get('Bcc') is None
    assert not email.is_multipart() and email.get_content_type() == 'text/plain'
    assert all(value not in str(email) for value in (*SECRET_NAMES, 'feedback-fixture-reader', '19017'))
    flashed = c.get(result.location, base_url=BASE)
    assert 'Сообщение принято почтовым сервером' in flashed.text
    assert text not in flashed.text and RECIPIENT not in flashed.text
    with sqlite3.connect(tmp/'rate.sqlite3') as rate:
        key, stamp = rate.execute('select account_key, created from attempts').fetchone()
        assert re.fullmatch(r'[0-9a-f]{64}', key)
        assert stamp > 0
    assert (tmp/'rate.sqlite3').stat().st_mode & 0o777 == 0o600


def test_not_configured_disabled_and_refusal(setup):
    app, sink, client, tmp = setup
    c = client()
    for value, suppress in [('', False), ('one@example.invalid,two@example.invalid', False),
                            (RECIPIENT, True), ('bad\nBcc: other@example.invalid', False)]:
        app.config.update(DEVELOPER_FEEDBACK_TO=value, MAIL_SUPPRESS_SEND=suppress)
        form, token = get_form(c)
        assert 'Приём сообщений по почте сейчас недоступен' in form.text
        result = send(c, token)
        assert result.status_code == 503
        assert 'Сообщение не отправлено' in result.text
        assert not sink.messages and not (tmp/'rate.sqlite3').exists()
    app.config.update(DEVELOPER_FEEDBACK_TO=RECIPIENT, MAIL_SUPPRESS_SEND=False)
    sink.reject = True
    _, token = get_form(c)
    result = send(c, token, message='Текст остаётся')
    assert result.status_code == 503
    assert 'Отправку не удалось подтвердить' in result.text and 'Текст остаётся' in result.text
    assert 'Сообщение принято почтовым сервером' not in result.text and not sink.messages
    # A refused attempt consumes the cooldown too, even after SMTP recovers.
    sink.reject = False
    result = send(c, token)
    assert result.status_code == 429 and 0 < int(result.headers['Retry-After']) <= ACCOUNT_INTERVAL
    assert not sink.messages


def test_auth_csrf_size_and_nontext_rejected(setup):
    app, sink, client, tmp = setup
    anonymous = app.test_client()
    assert anonymous.get(URL, base_url=BASE).status_code == 302
    assert client(9019).get(URL, base_url=BASE).status_code == 302
    assert client(9020).get(URL, base_url=BASE).status_code == 403
    c = client()
    _, token = get_form(c)
    assert c.post(URL, data={'subject':'a','message':'b'}, base_url=BASE).status_code == 400
    assert c.post(URL, data={'subject':'a','message':'b','csrf_token':token},
                  base_url=BASE, headers={'Referer':'https://foreign.invalid'}).status_code == 400
    for subject, message in [('', 'a'), ('a', ' '), ('x'*121, 'a'), ('a', 'x'*4001),
                             ('hey\r\nCc: test@example.invalid', 'x'), ('x\x00', 'a'), ('x', 'a\x00')]:
        bad = send(c, token, subject=subject, message=message)
        assert bad.status_code == 400 and RECIPIENT not in bad.text
    assert send(c, token, recipient='other@example.invalid').status_code == 400
    assert send(c, token, sender='other@example.invalid').status_code == 400
    oversized = send(c, token, message='x'*70000)
    assert oversized.status_code == 413
    multi = c.post(URL, data=dict(subject='test',message='body',csrf_token=token,
                  file=(io.BytesIO(b'synthetic'), 'test.txt')), base_url=BASE,
                  headers={'Referer':BASE+URL})
    assert multi.status_code == 415
    assert not sink.messages and not (tmp/'rate.sqlite3').exists()


def test_repeat_and_rate_store_failure(setup):
    app, sink, client, tmp = setup
    c = client()
    _, token = get_form(c)
    assert send(c, token).status_code == 303
    retry = send(c, token)
    assert retry.status_code == 429 and 0 < int(retry.headers['Retry-After']) <= ACCOUNT_INTERVAL
    malicious_draft = send(c, token, message='</textarea><script>alert(1)</script>')
    assert malicious_draft.status_code == 429
    assert '<script>alert(1)</script>' not in malicious_draft.text
    assert '&lt;/textarea&gt;&lt;script&gt;alert(1)&lt;/script&gt;' in malicious_draft.text
    assert len(sink.messages) == 1
    # Unavailable rate storage fails closed, not an unrestricted fallback.
    with patch('developer_feedback.reserve_attempt', side_effect=sqlite3.OperationalError('synthetic')):
        d = client(9018)
        _, dt = get_form(d)
        result = send(d, dt)
        assert result.status_code == 503 and 'Сообщение не отправлено' in result.text
    assert len(sink.messages) == 1


def test_atomic_rate_across_connections_and_expiry(tmp_path):
    path = tmp_path/'shared.sqlite3'
    now = 123456
    # Each call opens a separate connection to the same persistent store.
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _:reserve_attempt(path, 'one', now), range(8)))
    assert results.count(0) == 1 and all(r in (0, ACCOUNT_INTERVAL) for r in results)
    for i in range(1, ACCOUNT_LIMIT):
        assert reserve_attempt(path, 'one', now+i*ACCOUNT_INTERVAL) == 0
    assert reserve_attempt(path, 'one', now+ACCOUNT_LIMIT*ACCOUNT_INTERVAL) > 0
    for i in range(SITE_LIMIT - ACCOUNT_LIMIT):
        assert reserve_attempt(path, f'other-{i}', now+ACCOUNT_LIMIT*ACCOUNT_INTERVAL) == 0
    assert reserve_attempt(path, 'site-overflow', now+ACCOUNT_LIMIT*ACCOUNT_INTERVAL) > 0
    # Reopening after expiry clears old counters and no messages were stored.
    assert reserve_attempt(path, 'one', now+WINDOW_SECONDS+ACCOUNT_LIMIT*ACCOUNT_INTERVAL) == 0
    with sqlite3.connect(path) as rate:
        assert rate.execute('select count(*) from attempts').fetchone() == (1,)
        assert [r[1] for r in rate.execute('pragma table_info(attempts)')] == ['account_key','created']
