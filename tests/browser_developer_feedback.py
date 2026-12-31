"""Desktop/mobile actual profile-menu feedback through a synthetic SMTP sink."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(SECRET_KEY='feedback-browser-fixture', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Tree, TreePermission, User, db
from feedback_mail_sink import feedback_sink


def main():
    with tempfile.TemporaryDirectory(prefix='tree-feedback-browser-') as td, feedback_sink() as sink:
        temp = Path(td)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///' + str(temp / 'test.db'),
                              SECRET_KEY='feedback-browser-test-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
                              SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=False, MAIL_SERVER='127.0.0.1',
                              MAIL_PORT=sink.server_address[1], MAIL_USE_TLS=False, MAIL_USE_SSL=False,
                              MAIL_USERNAME=None, MAIL_PASSWORD=None, MAIL_TIMEOUT=3,
                              MAIL_ADMIN_IDS=set(), SITE_ADMIN_IDS=set(), UPLOAD_FOLDER=str(temp / 'uploads'),
                              AUDIO_FOLDER=str(temp / 'audio'), DOCUMENT_FOLDER=str(temp / 'documents'),
                              MAIL_DEFAULT_SENDER='site@example.invalid', DEVELOPER_FEEDBACK_TO='developer@example.invalid',
                              DEVELOPER_FEEDBACK_RATE_FILE=str(temp/'feedback-rate.sqlite3'), YANDEX_MAPS_API_KEY=None))
        password = 'feedback-browser-fixture'
        with app.app_context():
            for width in (320, 390, 1280):
                owner = User(username=f'feedback-fixture-{width}', email=f'fixture-{width}@example.invalid',
                             is_confirmed=True, password_hash=generate_password_hash(password))
                owner.account = Account(verified_email=owner.email)
                db.session.add(owner); db.session.flush()
                tree = Tree(name=f'Synthetic confidential tree {width}', user_id=owner.id)
                db.session.add(tree); db.session.flush()
                db.session.add(TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'))
            db.session.commit()
        server = make_server('127.0.0.1', 0, app, threaded=True, ssl_context=(str(cert), str(key)))
        base = f'https://127.0.0.1:{server.server_port}'
        app.config['PUBLIC_BASE_URL'] = base
        thread = Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            with sync_playwright() as pw:
                args = {'headless': True, 'args': ['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path'] = os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser = pw.chromium.launch(**args)
                for index, width in enumerate((320, 390, 1280)):
                    ctx = browser.new_context(ignore_https_errors=True, service_workers='block',
                                              viewport={'width': width, 'height': 844})
                    ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                    page = ctx.new_page(); errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(base + '/login')
                    page.locator('[name=username]').fill(f'feedback-fixture-{width}')
                    page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    account = page.get_by_role('button', name=f'Меню профиля · feedback-fixture-{width}')
                    account.click()
                    link = page.get_by_role('link', name='Написать разработчику')
                    expect(link).to_be_visible()
                    link.click()
                    expect(page).to_have_url(base + '/developer-feedback')
                    expect(page.get_by_role('heading', name='Написать разработчику')).to_be_visible()
                    assert 'developer@example.invalid' not in page.content()
                    subject = page.get_by_role('textbox', name='Тема')
                    message = page.get_by_role('textbox', name='Сообщение')
                    button = page.get_by_role('button', name='Отправить сообщение')
                    for size in (32, 16):
                        page.evaluate('(size) => document.documentElement.style.fontSize = size + "px"', size)
                        for control in (subject, message, button):
                            box = control.bounding_box()
                            assert box and box['x'] >= -1 and box['x']+box['width'] <= width+1, (width,size,box)
                            assert box['height'] >= 44, (width,size,box)
                    subject.fill('Пожелание')
                    message.fill('Проверка синтетического письма')
                    button.click()
                    expect(page.get_by_text('Сообщение принято почтовым сервером.', exact=False)).to_be_visible()
                    expect(subject).to_have_value(''); expect(message).to_have_value('')
                    assert len(sink.messages) == index+1
                    _, envelope, letter = sink.messages[-1]
                    assert envelope == [b'TO:<developer@example.invalid>']
                    assert letter['Subject'] == 'myTreeFamily · Обратная связь: Пожелание'
                    assert letter.get_body(preferencelist=('plain',)).get_content().rstrip() == 'Проверка синтетического письма'
                    assert f'Synthetic confidential tree {width}' not in str(letter)
                    assert f'fixture-{width}@example.invalid' not in str(letter)
                    page.reload()
                    assert len(sink.messages) == index+1
                    subject.fill('Повтор')
                    message.fill('Черновик без потерь')
                    button.click()
                    expect(page.get_by_text('Слишком частая отправка.', exact=False)).to_be_visible()
                    expect(message).to_have_value('Черновик без потерь')
                    assert len(sink.messages) == index+1
                    assert not errors, errors
                    print(f'{width}px / 16+32px text: profile menu, form controls, SMTP acceptance, refresh and rate-limit PASS')
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: authenticated feedback menu and form at desktop/mobile; actual local SMTP, no duplicate on refresh, draft retained on 429.')


if __name__ == '__main__':
    main()
