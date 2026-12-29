"""Large synthetic tree directory: real paging, stable order, privacy and bulk scope."""
from pathlib import Path
import runpy
import re
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import make_url
from werkzeug.security import generate_password_hash

from app import create_app
from models import CardPrivacy, Person, Tree, TreePermission, User, db, utc_now


@pytest.fixture(params=('sqlite','postgres'))
def directory_app(tmp_path, request):
    uri='sqlite://'; engine=None; schema=None; options={}
    if request.param == 'postgres':
        uri=os.getenv('FAMILY_TEST_POSTGRES_URI')
        if not uri:
            pytest.skip('Explicit isolated PostgreSQL test database not supplied')
        parsed=make_url(uri)
        if parsed.host not in ('127.0.0.1','localhost','::1') or parsed.database!='family_test_db' or parsed.get_backend_name()!='postgresql':
            pytest.fail('Only local disposable PostgreSQL family_test_db is allowed')
        schema='directory_test_'+uuid4().hex
        engine=create_engine(uri)
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE SCHEMA '+schema)
        options={'connect_args':{'options':'-c search_path='+schema}}
        def cleanup_schema():
            with engine.begin() as conn:
                conn.exec_driver_sql('DROP SCHEMA '+schema+' CASCADE')
            engine.dispose()
        request.addfinalizer(cleanup_schema)
    app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI=uri, SQLALCHEMY_ENGINE_OPTIONS=options, SECRET_KEY='directory-fixture',
        WTF_CSRF_ENABLED=False, MAIL_SUPPRESS_SEND=True, SITE_ADMIN_IDS=set(), MAIL_ADMIN_IDS=set(),
        UPLOAD_FOLDER=str(tmp_path/'photos'), DOCUMENT_FOLDER=str(tmp_path/'documents'),
        AUDIO_FOLDER=str(tmp_path/'audio'), YANDEX_MAPS_API_KEY=None))
    with app.app_context():
        for uid in (1, 2):
            db.session.add(User(id=uid, username=f'fixture-{uid}', password_hash=generate_password_hash('synthetic-password'),
                                email=f'{uid}@example.invalid', is_confirmed=True))
        db.session.flush()
        for uid in (1,2):
            db.session.add(Tree(id=uid, user_id=uid, name=f'Synthetic tree {uid}'))
        db.session.flush()
        db.session.add_all([TreePermission(user_id=1,tree_id=1,role='owner'),TreePermission(user_id=2,tree_id=2,role='owner'),
                            TreePermission(user_id=2,tree_id=1,role='viewer')])
        for n in range(1,124):
            db.session.add(Person(id=n,tree_id=1,surname='Синтетика',name='Same' if 30<=n<=70 else f'Fixture{n:03}',
                gender='M',birth_year=1940+n%60,birth_city='Омск'))
        db.session.add(Person(id=124,tree_id=1,surname='Филина',name='Пётр',gender='F',birth_year=1980,
                             birth_city='Омск',extra_info='Private synthetic note'))
        db.session.add(Person(id=125,tree_id=1,surname='Removed',name='Removed',gender='M',deleted_at=utc_now()))
        db.session.add(Person(id=126,tree_id=2,surname='Foreign',name='Foreign private',gender='M',extra_info='Foreign secret'))
        db.session.flush()
        db.session.add(CardPrivacy(person_id=124,audiences={'notes':[]}))
        db.session.commit()
    yield app
    with app.app_context():
        db.session.remove(); db.engine.dispose()


def client(app, uid, tree=1):
    browser=app.test_client()
    with browser.session_transaction() as state:
        state['_user_id']=str(uid); state['active_tree_id']=tree
    return browser


def test_directory_real_sql_paging_and_stable_order(directory_app):
    owner=client(directory_app,1)
    with directory_app.app_context():
        recorded=[]
        engine=db.engine
        def observe(conn,cursor,statement,parameters,context,executemany):
            recorded.append(statement)
        event.listen(engine,'before_cursor_execute',observe)
        try:
            html=owner.get('/tree').text
            data=owner.get('/tree/data?page=2')
        finally:
            event.remove(engine,'before_cursor_execute',observe)
    assert len(re.findall(r'<input[^>]+name="person_ids"', html))==50 and 'показано 1–50' in html
    assert html.split('id="parent-choice"',1)[1].split('</select>',1)[0].count('<option')==51
    assert 'Страница 1 из 3' in html and 'Выбрать все на странице' in html
    assert 'Foreign private' not in html and 'Removed' not in html
    assert data.status_code==200 and data.cache_control.no_store and data.cache_control.private
    assert len(data.json['persons'])==50 and data.json['total']==124
    assert any('LIMIT' in q.upper() and 'OFFSET' in q.upper() and 'PERSON' in q.upper() for q in recorded)
    assert not any('person.extra_info' in q.lower() for q in recorded)
    pages=[owner.get(f'/tree/data?page={n}').json for n in (1,2,3)]
    ids=[p['id'] for page in pages for p in page['persons']]
    with directory_app.app_context():
        expected=[row.id for row in Person.query.filter_by(tree_id=1,deleted_at=None).order_by(Person.surname,Person.name,Person.id)]
    assert ids==expected and len(ids)==len(set(ids))==124
    assert [page['has_more'] for page in pages]==[True,True,False]
    assert owner.get('/tree?page=10000').status_code==302
    assert 'page=3' in owner.get('/tree?page=10000').location
    assert 'Страница 2 из 3' in owner.get('/tree?page=2&search=Синтетика').text
    assert 'search=' in owner.get('/tree?page=2&search=Синтетика').text


def test_directory_unicode_privacy_and_stale_tree_context(directory_app):
    owner, viewer=client(directory_app,1),client(directory_app,2)
    for browser in (owner,viewer):
        result=browser.get('/tree/data',query_string={'search':'ПЕТР Филина','ye':'1','surname':'Филин',
                                                      'birth_city_search':'ОМСК','birth_year_from':1980,'birth_year_to':1980})
        assert [p['id'] for p in result.json['persons']]==[124]
        assert browser.get('/tree/data?search=Foreign').json['persons']==[]
    assert [p['id'] for p in owner.get('/tree/data?extra_info_search=Private').json['persons']]==[124]
    assert viewer.get('/tree/data?extra_info_search=Private').json['persons']==[]
    assert 'Private synthetic note' not in str(viewer.get('/tree/data?search=Филина').json)
    assert 'parent-choice' not in viewer.get('/tree').text
    assert owner.get('/tree/data?tree_context=2').status_code==409
    assert owner.get('/tree?tree_context=2').status_code==409
    assert owner.post('/mass_action',data={'tree_context':2,'person_ids':1,'action':'delete'}).status_code==409
    assert viewer.post('/mass_action',data={'tree_context':1,'person_ids':1,'action':'delete'}).status_code==403
    with directory_app.app_context():
        assert db.session.get(Person,1).deleted_at is None


def test_directory_index_additive_migration(directory_app):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    migration=runpy.run_path(str(Path(__file__).resolve().parents[1]/'migrations/versions/741ce1b27b90_directory_index.py'))
    with directory_app.app_context():
        with db.engine.begin() as conn:
            conn.exec_driver_sql('DROP INDEX ix_person_tree_directory')
            with Operations.context(MigrationContext.configure(conn)):
                migration['upgrade'](); migration['upgrade']()
            assert any(i['name']=='ix_person_tree_directory' for i in inspect(conn).get_indexes('person'))
        assert Person.query.count()==126
