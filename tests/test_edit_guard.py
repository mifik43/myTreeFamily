"""Concurrent/stale edits tested with synthetic cards, actor scope and field privacy."""
import io
import os
import re
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from werkzeug.security import generate_password_hash

from app import create_app
from models import AuditLog, CardPrivacy, Person, Photo, Tree, TreePermission, User, db


@pytest.fixture(params=('sqlite','postgres'))
def edit_app(tmp_path, request):
    uri='sqlite:///'+str(tmp_path/'edit-test.sqlite'); options={}
    if request.param == 'postgres':
        uri=os.getenv('FAMILY_TEST_POSTGRES_URI')
        if not uri:
            pytest.skip('Explicit isolated PostgreSQL test DB not supplied')
        parsed=make_url(uri)
        if parsed.host not in ('127.0.0.1','localhost','::1') or parsed.database!='family_test_db' or parsed.get_backend_name()!='postgresql':
            pytest.fail('Only local disposable PostgreSQL family_test_db is allowed')
        schema='edit_guard_test_'+uuid4().hex; engine=create_engine(uri)
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE SCHEMA '+schema)
        options={'connect_args':{'options':'-c search_path='+schema}}
        def cleanup_schema():
            with engine.begin() as conn:
                conn.exec_driver_sql('DROP SCHEMA '+schema+' CASCADE')
            engine.dispose()
        request.addfinalizer(cleanup_schema)
    app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI=uri,SQLALCHEMY_ENGINE_OPTIONS=options,
        SECRET_KEY='guard-fixture',WTF_CSRF_ENABLED=False,MAIL_SUPPRESS_SEND=True,SITE_ADMIN_IDS=set(),MAIL_ADMIN_IDS=set(),
        UPLOAD_FOLDER=str(tmp_path/'photos'),DOCUMENT_FOLDER=str(tmp_path/'documents'),AUDIO_FOLDER=str(tmp_path/'audio'),YANDEX_MAPS_API_KEY=None))
    with app.app_context():
        for uid in (1,2):
            db.session.add(User(id=uid,username=f'user{uid}',password_hash=generate_password_hash('synthetic-password'),
                                email=f'{uid}@example.invalid',is_confirmed=True))
        db.session.flush()
        db.session.add_all([Tree(id=1,user_id=1,name='Synthetic family'),Tree(id=2,user_id=2,name='Other family')]);db.session.flush()
        db.session.add_all([TreePermission(user_id=1,tree_id=1,role='owner'),TreePermission(user_id=2,tree_id=1,role='editor'),
                            TreePermission(user_id=2,tree_id=2,role='owner')])
        db.session.add_all([Person(id=1,tree_id=1,surname='Fixture',name='Person',gender='M',birth_year=1980,
                                  birth_city='Original city',extra_info='Owner secret',social_vk='Hidden contact'),
                            Person(id=2,tree_id=1,surname='Fixture',name='Sibling',gender='M'),
                            Person(id=3,tree_id=2,surname='Foreign',name='Secret',gender='F')]);db.session.flush()
        db.session.add(CardPrivacy(person_id=1,audiences={'notes':[],'contacts':[]}));db.session.commit()
    yield app
    with app.app_context():
        db.session.remove();db.engine.dispose()


def client(app, uid, tree=1):
    browser=app.test_client()
    with browser.session_transaction() as state:
        state['_user_id']=str(uid);state['active_tree_id']=tree
    return browser


def token(client, person_id=1):
    form=client.get(f'/person/{person_id}/edit')
    assert form.status_code==200
    return re.search(r'name="edit_token" value="([^"]+)"',form.text)[1]


def data(value, **changes):
    return {'tree_context':1,'edit_token':value,'surname':'Fixture','name':'Person','gender':'M',
            'birth_date_input':'1980','birth_city':'Original city',**changes}



def test_stale_visible_edit_does_not_save_or_upload(edit_app):
    owner,editor=client(edit_app,1),client(edit_app,2)
    t1,t2=token(owner),token(editor)
    assert owner.post('/person/1/edit',data=data(t1,birth_city='Winner city')).status_code==302
    result=editor.post('/person/1/edit',data=data(t2,birth_city='Losing draft',extra_info='Injected hidden draft',
                                               photos=(io.BytesIO(b'synthetic'), 'new.jpg')))
    assert result.status_code==409
    assert 'Карточка изменилась' in result.text and 'Winner city' in result.text and 'Losing draft' in result.text
    for hidden in ('Owner secret','Hidden contact','Injected hidden draft'):
        assert hidden not in result.text
    with edit_app.app_context():
        assert db.session.get(Person,1).birth_city=='Winner city'
        assert AuditLog.query.filter_by(person_id=1,action='update').count()==1
        assert Photo.query.count()==0
        assert not list(Path(edit_app.config['UPLOAD_FOLDER']).glob('*'))
    assert editor.post('/person/1/edit',data=data(token(editor),birth_city='Reviewed change')).status_code==302
    with edit_app.app_context():
        assert db.session.get(Person,1).birth_city=='Reviewed change'


def test_hidden_field_change_does_not_reveal_itself_or_get_overwritten(edit_app):
    owner,editor=client(edit_app,1),client(edit_app,2)
    t1,t2=token(owner),token(editor)
    assert 'Owner secret' not in editor.get('/person/1/edit').text
    assert owner.post('/person/1/edit',data=data(t1,extra_info='Secret updated',social_vk='Updated hidden contact')).status_code==302
    assert token(editor)==t2  # Hidden field changes do not create an observable conflict.
    assert editor.post('/person/1/edit',data=data(t2,birth_city='New visible city',extra_info='Attempt to overwrite',social_vk='Attempt contact')).status_code==302
    with edit_app.app_context():
        p=db.session.get(Person,1)
        assert (p.birth_city,p.extra_info,p.social_vk)==('New visible city','Secret updated','Updated hidden contact')


def test_tokens_bound_to_actor_tree_person_and_privacy_revocation(edit_app):
    owner,editor=client(edit_app,1),client(edit_app,2)
    owner_token=token(owner)
    assert owner.post('/person/2/edit',data=data(owner_token)).status_code==409
    assert editor.post('/person/1/edit',data=data(owner_token)).status_code==409
    assert owner.post('/person/1/edit',data=data(owner_token,tree_context=2)).status_code==409
    assert owner.post('/person/1/edit',data=data('tampered')).status_code==409
    assert editor.get('/person/3/edit').status_code==404
    with edit_app.app_context():
        db.session.get(CardPrivacy,1).audiences={'notes':[2],'contacts':[]};db.session.commit()
    visible_token=token(editor)
    assert 'Owner secret' in editor.get('/person/1/edit').text
    assert owner.post('/person/1/privacy',data={'tree_context':1,'notes':'owner','contacts':'owner'}).status_code==302
    result=editor.post('/person/1/edit',data=data(visible_token,extra_info='Former draft hidden now'))
    assert result.status_code==409
    assert 'Owner secret' not in result.text and 'Former draft hidden now' not in result.text
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).one().role='viewer';db.session.commit()
    assert editor.post('/person/1/edit',data=data(visible_token)).status_code==403
    with edit_app.app_context():
        assert db.session.get(Person,1).extra_info=='Owner secret'
        assert AuditLog.query.filter_by(person_id=1,action='update').count()==0


def test_two_concurrent_edits_only_one_wins(edit_app):
    owner,editor=client(edit_app,1),client(edit_app,2)
    t1,t2=token(owner),token(editor);barrier=Barrier(2)
    def save(browser,t,value):
        barrier.wait()
        return browser.post('/person/1/edit',data=data(t,birth_city=value)).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(save,owner,t1,'One city');second=pool.submit(save,editor,t2,'Other city')
        assert sorted((first.result(),second.result()))==[302,409]
    with edit_app.app_context():
        assert db.session.get(Person,1).birth_city in ('One city','Other city')
        assert AuditLog.query.filter_by(person_id=1,action='update').count()==1


def test_failed_edit_rolls_back_uploaded_file(edit_app):
    owner=client(edit_app,1)
    t=token(owner)
    with patch('person_routes.revisions.record',side_effect=RuntimeError('synthetic failure')):
        response=owner.post('/person/1/edit',data=data(t,birth_city='Failed draft',photos=(io.BytesIO(b'synthetic'),'pending.jpg')))
    assert response.status_code==200 and 'Не удалось сохранить изменения' in response.text
    with edit_app.app_context():
        assert db.session.get(Person,1).birth_city=='Original city'
        assert Photo.query.count()==0 and AuditLog.query.filter_by(person_id=1,action='update').count()==0
    assert not list(Path(edit_app.config['UPLOAD_FOLDER']).glob('*'))
