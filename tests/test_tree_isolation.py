"""Regression cases for separate account trees, legacy grants and sessions."""
import tempfile
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


@pytest.fixture
def family_app():
    with tempfile.TemporaryDirectory() as root:
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                               SECRET_KEY='isolated-family-test', WTF_CSRF_ENABLED=False,
                               MAIL_SUPPRESS_SEND=True, SITE_ADMIN_IDS=set(), MAIL_ADMIN_IDS=set(),
                               UPLOAD_FOLDER=root, DOCUMENT_FOLDER=str(Path(root)/'documents'),
                               AUDIO_FOLDER=str(Path(root)/'audio'), YANDEX_MAPS_API_KEY=None))
        with app.app_context():
            owner = User(id=1, username='owner-test', password_hash=generate_password_hash('owner-test-pass'),
                         email='owner@example.invalid', is_confirmed=True)
            db.session.add(owner)
            db.session.flush()
            tree = Tree(id=1, name='Закрытое дерево владельца', user_id=1)
            db.session.add(tree)
            db.session.flush()
            db.session.add_all([TreePermission(user_id=1, tree_id=1, role='owner'),
                                Person(id=1, tree_id=1, surname='ЧужаяСемья', name='Секрет', gender='M')])
            db.session.commit()
        yield app
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


def login(client, username, password):
    return client.post('/login', data={'username':username, 'password':password})


def test_signup_in_same_browser_clears_previous_owner_session(family_app):
    client = family_app.test_client()
    assert login(client, 'owner-test', 'owner-test-pass').status_code == 302
    assert 'ЧужаяСемья' in client.get('/tree').text
    response = client.post('/register', data={
        'username':'new-test','password':'new-test-pass','email':'new@example.invalid',
        'surname':'НоваяСемья','name':'Тест','gender':'M',
    })
    assert response.status_code == 302
    with client.session_transaction() as browser:
        assert '_user_id' not in browser and 'active_tree_id' not in browser
    assert client.get('/tree').status_code == 302
    assert family_app.test_cli_runner().invoke(args=['confirm-user','new-test']).exit_code == 0
    assert login(client,'new-test','new-test-pass').status_code == 302
    page = client.get('/tree').text
    assert 'НоваяСемья' in page and 'ЧужаяСемья' not in page
    assert client.get('/person/1').status_code == 404
    assert client.post('/tree/switch',data={'tree_id':1}).status_code == 403
    persons = client.get('/tree/data').json['persons']
    assert [person['surname'] for person in persons] == ['НоваяСемья']
    with family_app.app_context():
        user = User.query.filter_by(username='new-test').one()
        assert user.account.session_key
        assert [(p.tree.user_id, p.role) for p in user.tree_permissions] == [(user.id,'owner')]
        uid = user.id
    # An old bare-ID cookie cannot attach to a newly registered account.
    stale = family_app.test_client()
    with stale.session_transaction() as browser:
        browser['_user_id'] = str(uid)
        browser['active_tree_id'] = 1
    assert stale.get('/tree').status_code == 302


def test_legacy_owned_tree_without_permission_is_prioritized(family_app):
    with family_app.app_context():
        user = User(id=2, username='legacy-test', password_hash=generate_password_hash('legacy-pass'),
                    email='legacy@example.invalid', is_confirmed=True)
        db.session.add(user)
        db.session.flush()
        db.session.add(TreePermission(user_id=2, tree_id=1, role='viewer'))
        own = Tree(id=2, name='Личное дерево из старой версии', user_id=2)
        db.session.add(own)
        db.session.flush()
        db.session.add(Person(tree_id=2, surname='СвояСемья', name='Тест', gender='F'))
        db.session.commit()
    client = family_app.test_client()
    assert login(client,'legacy-test','legacy-pass').status_code == 302
    with client.session_transaction() as browser:
        assert browser['active_tree_id'] == 2
    assert 'СвояСемья' in client.get('/tree').text
    assert 'ЧужаяСемья' not in str(client.get('/tree/data').json)
    # Legitimate explicit sharing still works; it is not silently removed.
    assert client.post('/tree/switch',data={'tree_id':1}).status_code == 302
    assert 'ЧужаяСемья' in client.get('/tree').text
    assert client.post('/tree/personal').status_code == 302
    assert 'СвояСемья' in client.get('/tree').text
    with family_app.app_context():
        assert Tree.query.filter_by(user_id=2).count() == 1


def test_invited_account_can_create_personal_tree_without_losing_invite(family_app):
    with family_app.app_context():
        db.session.add(User(id=2, username='invite-test', password_hash=generate_password_hash('invite-pass'),
                            email='invite@example.invalid', is_confirmed=True, surname='Личный', name='Профиль', gender='M'))
        db.session.flush()
        db.session.add(TreePermission(user_id=2, tree_id=1, role='viewer'))
        db.session.commit()
    client = family_app.test_client()
    assert login(client,'invite-test','invite-pass').status_code == 302
    assert 'ЧужаяСемья' in client.get('/tree').text
    assert client.post('/tree/personal').status_code == 302
    assert client.post('/tree/personal').status_code == 302
    assert 'Личный Профиль' in client.get('/').text
    assert 'ЧужаяСемья' not in client.get('/tree').text
    with family_app.app_context():
        assert Tree.query.filter_by(user_id=2).count() == 1
        assert TreePermission.query.filter_by(user_id=2, tree_id=1, role='viewer').count() == 1
    family_app.config['WTF_CSRF_ENABLED'] = True
    assert client.post('/tree/personal').status_code == 400


def test_registration_reserves_orphan_account_ids(family_app):
    with family_app.app_context():
        # Simulate a legacy import with disabled foreign keys; no production data.
        db.session.execute(db.text('PRAGMA foreign_keys=OFF'))
        db.session.add(Account(user_id=2, session_key='legacy-account-test'))
        db.session.commit()
        db.session.execute(db.text('PRAGMA foreign_keys=ON'))
    client = family_app.test_client()
    result = client.post('/register', data={
        'username':'fresh-test','password':'fresh-pass','email':'fresh@example.invalid',
        'surname':'Своя','name':'Персона','gender':'M'})
    assert result.status_code == 302
    with family_app.app_context():
        user = User.query.filter_by(username='fresh-test').one()
        assert user.id > 2
        assert user.account.session_key != 'legacy-account-test'
        assert db.session.get(Account, 2).session_key == 'legacy-account-test'


def test_read_only_access_audit_reports_legacy_counts_without_family_content(family_app):
    with family_app.app_context():
        TreePermission.query.filter_by(user_id=1, tree_id=1).delete()
        db.session.commit()
    result = family_app.test_cli_runner().invoke(args=['audit-tree-access'])
    assert result.exit_code == 0
    assert 'Деревья без отдельной записи прав владельца: 1' in result.output
    assert 'Данные не изменены' in result.output
    assert 'ЧужаяСемья' not in result.output and 'owner-test' not in result.output
    with family_app.app_context():
        assert TreePermission.query.count() == 0
        assert Tree.query.count() == 1


def test_postgresql_restored_sequence_and_concurrent_registration():
    """Only runs against an explicitly supplied disposable local PostgreSQL DB."""
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy.engine import make_url

    uri = os.environ.get('FAMILY_TEST_POSTGRES_URI')
    if not uri:
        pytest.skip('Specify disposable FAMILY_TEST_POSTGRES_URI')
    parsed = make_url(uri)
    if (parsed.get_backend_name() != 'postgresql' or parsed.database != 'family_test_db'
            or parsed.host not in ('127.0.0.1', 'localhost', '::1')):
        pytest.fail('Only a local disposable PostgreSQL database family_test_db is allowed')
    app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI=uri,
                           SECRET_KEY='isolated-family-pg-test', WTF_CSRF_ENABLED=False, MAIL_SUPPRESS_SEND=True,
                           SITE_ADMIN_IDS=set(), MAIL_ADMIN_IDS=set(), YANDEX_MAPS_API_KEY=None))
    with app.app_context():
        # Simulate restored explicit IDs while the serial sequence is still low.
        owner = User(id=10, username='restore-owner', password_hash='unused', email='owner@example.invalid', is_confirmed=True)
        db.session.add(owner)
        db.session.flush()
        tree = Tree(name='Private test tree', user_id=owner.id)
        db.session.add(tree)
        db.session.flush()
        db.session.add(TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'))
        db.session.commit()
    barrier = Barrier(2)

    def register(index):
        client = app.test_client()
        barrier.wait(timeout=10)
        return client.post('/register', data=dict(username=f'new-pg-{index}', password='synthetic-pass',
                           email=f'new-pg-{index}@example.invalid', surname='Тест', name='Пользователь', gender='M')).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(register, (1, 2))) == [302, 302]
    with app.app_context():
        rows = User.query.filter(User.username.like('new-pg-%')).order_by(User.id).all()
        assert len(rows) == 2 and rows[0].id > 10 and rows[1].id > rows[0].id
        for user in rows:
            assert user.account.session_key
            assert len(user.tree_permissions) == 1
            assert user.tree_permissions[0].tree.user_id == user.id
        db.session.remove()
        db.engine.dispose()
