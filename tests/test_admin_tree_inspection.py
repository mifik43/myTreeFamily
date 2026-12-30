"""Administrative tree inspection is a separate verified-email read-only capability."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url

from app import create_app
from models import Account, AdminLog, CardPrivacy, Marriage, Person, SiblingLink, Tree, TreePermission, User, db, utc_now


@pytest.fixture(params=('sqlite', 'postgres'))
def inspection_app(tmp_path, request):
    uri = 'sqlite://'
    options = {}
    if request.param == 'postgres':
        uri = os.getenv('FAMILY_TEST_POSTGRES_URI')
        if not uri:
            pytest.skip('Explicit isolated PostgreSQL test database not supplied')
        parsed = make_url(uri)
        if parsed.host not in ('127.0.0.1', 'localhost', '::1') or parsed.database != 'family_test_db' or parsed.get_backend_name() != 'postgresql':
            pytest.fail('Only local disposable PostgreSQL family_test_db is allowed')
        schema = 'inspection_test_' + uuid4().hex
        engine = create_engine(uri)
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE SCHEMA ' + schema)
        options = {'connect_args': {'options': '-c search_path=' + schema}}

        def cleanup_schema():
            with engine.begin() as conn:
                conn.exec_driver_sql('DROP SCHEMA ' + schema + ' CASCADE')
            engine.dispose()
        request.addfinalizer(cleanup_schema)
    app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI=uri, SQLALCHEMY_ENGINE_OPTIONS=options,
                          SECRET_KEY='inspection-fixture', WTF_CSRF_ENABLED=False,
                          SITE_ADMIN_IDS={1, 3}, SITE_TREE_INSPECTOR_EMAIL='inspector@example.invalid',
                          MAIL_ADMIN_IDS=set(), MAIL_SUPPRESS_SEND=True, YANDEX_MAPS_API_KEY=None,
                          UPLOAD_FOLDER=str(tmp_path/'photos'), DOCUMENT_FOLDER=str(tmp_path/'documents'),
                          AUDIO_FOLDER=str(tmp_path/'audio')))
    with app.app_context():
        for uid, email in ((1,'inspector@example.invalid'), (2,'owner@example.invalid'), (3,'other-admin@example.invalid')):
            user = User(id=uid, username=f'fixture-user-{uid}', password_hash='unused', email=email, is_confirmed=True)
            user.account = Account(verified_email=email)
            db.session.add(user)
        db.session.flush()
        db.session.add_all([Tree(id=1,user_id=1,name='Собственное дерево'),
                            Tree(id=2,user_id=2,name='Чужое дерево Ёлкиных'),
                            Tree(id=3,user_id=3,name='Третье дерево')])
        db.session.flush()
        db.session.add_all(TreePermission(user_id=uid,tree_id=uid,role='owner') for uid in (1,2,3))
        db.session.add_all([
            Person(id=1,tree_id=1,surname='OutsideName',name='OutsideTree',gender='M'),
            Person(id=2,tree_id=2,surname='Ёлкин',name='Сергей',gender='M',birth_year=1940,death_year=1999),
            Person(id=3,tree_id=2,surname='Ёлкина',name='Вера',gender='F',birth_year=1942,maiden_name='Сидорова'),
            Person(id=4,tree_id=2,surname='Ёлкин',name='Алексей',gender='M',birth_year=1970,birth_month=12,birth_day=31,
                   birth_notes='PrivateDateNote',birth_city='PrivateCity',extra_info='PrivateBiography',
                   photo='secret-image.jpg',social_mail='private-mail@example.invalid',social_vk='PrivateVK',
                   social_ok='PrivateOK',social_telegram='PrivateTG',father_id=2,mother_id=3),
            Person(id=5,tree_id=2,surname='Ёлкина',name='Мария',gender='F',father_id=2,mother_id=3),
            Person(id=6,tree_id=2,surname='DeletedName',name='DeletedChild',gender='M',father_id=2,deleted_at=utc_now()),
            Person(id=7,tree_id=2,surname='BadLink',name='BadParent',gender='M',father_id=1,mother_id=6),
        ])
        db.session.flush()
        for pid in range(10, 40):
            db.session.add(Person(id=pid,tree_id=2,surname='Fixture',name=f'Child{pid}',gender='M',father_id=2))
        db.session.flush()
        db.session.add_all([Marriage(husband_id=2,wife_id=3), Marriage(husband_id=1,wife_id=4),
                            Marriage(husband_id=7,wife_id=6)])
        db.session.add_all([SiblingLink(person1_id=4,person2_id=5,tree_id=2,relation_type='sibling'),
                            SiblingLink(person1_id=4,person2_id=1,tree_id=2,relation_type='sibling'),
                            SiblingLink(person1_id=4,person2_id=7,tree_id=1,relation_type='sibling'),
                            CardPrivacy(person_id=4,audiences={'contacts':[],'notes':[]})])
        db.session.commit()
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def client(app, uid, tree=None):
    browser = app.test_client()
    with browser.session_transaction() as state:
        state['_user_id'] = str(uid)
        state['active_tree_id'] = tree or uid
    return browser


def test_access_requires_explicit_id_and_current_verified_address(inspection_app):
    reviewer = client(inspection_app, 1)
    ordinary = client(inspection_app, 2)
    other_admin = client(inspection_app, 3)
    for route in ('/admin/trees','/admin/trees/2'):
        assert ordinary.get(route).status_code == 403
        assert other_admin.get(route).status_code == 403
        assert ordinary.post(route, data={'q':'Ёлкин'}).status_code == 403
        assert other_admin.post(route, data={'q':'Ёлкин'}).status_code == 403
        assert reviewer.get(route).status_code == 200
    assert other_admin.get('/admin').status_code == 200
    assert '/admin/trees' not in other_admin.get('/admin').text
    assert '/admin/trees' in reviewer.get('/admin').text
    assert inspection_app.test_client().get('/admin/trees').status_code == 302
    assert reviewer.get('/admin/trees/999999').status_code == 404
    assert other_admin.get('/admin/trees/999999').status_code == 403

    inspection_app.config['SITE_ADMIN_IDS'] = {3}
    assert reviewer.get('/admin/trees').status_code == 403  # email is not an administrator grant
    inspection_app.config['SITE_ADMIN_IDS'] = {1,3}
    inspection_app.config['SITE_TREE_INSPECTOR_EMAIL'] = ''
    assert reviewer.get('/admin/trees').status_code == 403
    inspection_app.config['SITE_TREE_INSPECTOR_EMAIL'] = 'inspector@example.invalid'
    with inspection_app.app_context():
        user = db.session.get(User, 1)
        user.account.verified_email = None
        db.session.commit()
    assert reviewer.get('/admin/trees').status_code == 403
    with inspection_app.app_context():
        user = db.session.get(User, 1)
        user.account.verified_email = user.email
        user.is_confirmed = False
        db.session.commit()
    assert reviewer.get('/admin/trees').status_code == 403
    with inspection_app.app_context():
        user = db.session.get(User, 1)
        user.is_confirmed = True
        user.email = 'changed@example.invalid'
        db.session.commit()
    assert reviewer.get('/admin/trees').status_code == 403


def test_data_projection_scope_relations_pagination_audit_and_no_role_change(inspection_app):
    reviewer = client(inspection_app,1)
    catalogue = reviewer.get('/admin/trees')
    assert catalogue.status_code == 200
    assert catalogue.cache_control.private and catalogue.cache_control.no_store
    assert catalogue.headers['Referrer-Policy'] == 'same-origin'
    assert catalogue.headers['X-Robots-Tag'] == 'noindex, nofollow'
    assert 'Чужое дерево Ёлкиных' in catalogue.text and 'Третье дерево' in catalogue.text
    assert 'Персон: 35' in catalogue.text  # 5 active named + 30 generated, one deleted omitted
    filtered = reviewer.post('/admin/trees',data={'q':'елкиных'})
    assert 'Чужое дерево Ёлкиных' in filtered.text and 'Третье дерево' not in filtered.text

    statements = []
    with inspection_app.app_context():
        engine = db.engine

        def observe(_conn,_cursor,statement,_params,_context,_many):
            statements.append(statement.lower())
        event.listen(engine,'before_cursor_execute',observe)
        try:
            result = reviewer.post('/admin/trees/2',data={'q':'елкин сергей'})
            child = reviewer.post('/admin/trees/2',data={'q':'алексей'})
            bad = reviewer.post('/admin/trees/2',data={'q':'BadLink'})
        finally:
            event.remove(engine,'before_cursor_execute',observe)
    assert result.status_code == child.status_code == bad.status_code == 200
    assert 'Ёлкин Сергей' in result.text and 'Ёлкина Вера' in result.text
    assert '1940 — 1999' in result.text and 'Дети' in result.text
    assert 'Ещё: 26' in result.text and 'Супруги' in result.text
    assert 'Ёлкин Алексей' in child.text and 'Ёлкина Мария' in child.text
    assert 'Указанные брат/сестра' in child.text and 'Девичья фамилия: Сидорова' in child.text
    assert 'Не указан(а)' in bad.text
    for secret in ('OutsideName','OutsideTree','DeletedName','DeletedChild','PrivateDateNote','PrivateCity',
                   'PrivateBiography','secret-image.jpg','private-mail@example.invalid','PrivateVK','PrivateOK','PrivateTG','31.12.1970'):
        assert secret not in result.text+child.text+bad.text
    assert not any('person.extra_info' in q or 'person.social_mail' in q or 'person.photo' in q
                   or 'person.birth_day' in q or 'person.birth_city' in q for q in statements)
    page1=reviewer.get('/admin/trees/2')
    page2=reviewer.post('/admin/trees/2',data={'page':'2'})
    assert 'Страница 1 из 2' in page1.text and 'Страница 2 из 2' in page2.text
    assert 'aria-label="Fixture Child10"' in page1.text and 'aria-label="Fixture Child10"' not in page2.text
    assert reviewer.get('/admin/trees/2?page=999999').status_code == 200
    assert 'Страница 2 из 2' in reviewer.get('/admin/trees/2?page=999999').text
    assert reviewer.get('/person/4').status_code == 404
    assert reviewer.post('/tree/switch',data={'tree_id':2}).status_code == 403
    assert reviewer.get('/admin/trees/2/export').status_code == 404
    assert reviewer.post('/admin/trees/2',data={'action':'delete','person_id':'4'}).status_code == 200
    with reviewer.session_transaction() as state:
        assert state['active_tree_id'] == 1
    with inspection_app.app_context():
        assert db.session.get(Person,4).deleted_at is None
        assert TreePermission.query.filter_by(user_id=1,tree_id=2).count() == 0
        assert db.session.get(Tree,2).user_id == 2
        actions=[log.action for log in AdminLog.query.all()]
        assert actions and set(actions)=={'Просмотр каталога деревьев','Просмотр дерева №2'}
        assert set(log.actor_id for log in AdminLog.query.all()) == {1}
