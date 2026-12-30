"""Explicit empty personal trees, permissions and GEDCOM isolation on both databases."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import io
import os
import re
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import make_url

from app import create_app
from models import Activity, GedcomImportReceipt, Invite, Person, Tree, TreePermission, User, db, utc_now
from personal_trees import CREATION_EVENT, MAX_CREATIONS_PER_MINUTE, MAX_OWNED_TREES


GEDCOM = b"""0 HEAD
0 @I1@ INDI
1 NAME Parent /Branch/
1 SEX M
0 @I2@ INDI
1 NAME Child /Branch/
1 SEX F
0 @F1@ FAM
1 HUSB @I1@
1 CHIL @I2@
0 TRLR"""


@pytest.fixture(params=('sqlite', 'postgres'))
def additional_app(tmp_path, request):
    uri = 'sqlite:///' + str(tmp_path/'family.db')
    options = {}
    if request.param == 'postgres':
        uri = os.getenv('FAMILY_TEST_POSTGRES_URI')
        if not uri:
            pytest.skip('Specify disposable FAMILY_TEST_POSTGRES_URI')
        parsed = make_url(uri)
        if parsed.get_backend_name() != 'postgresql' or parsed.database != 'family_test_db' or parsed.host not in ('127.0.0.1','localhost','::1'):
            pytest.fail('Only a local isolated family_test_db PostgreSQL database is allowed')
        schema = 'extra_tree_' + uuid4().hex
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
                          SECRET_KEY='additional-tree-fixture', WTF_CSRF_ENABLED=False, MAIL_SUPPRESS_SEND=True,
                          SITE_ADMIN_IDS=set(), SITE_TREE_INSPECTOR_EMAIL='', MAIL_ADMIN_IDS=set(),
                          UPLOAD_FOLDER=str(tmp_path/'photos'), DOCUMENT_FOLDER=str(tmp_path/'documents'),
                          AUDIO_FOLDER=str(tmp_path/'audio'), YANDEX_MAPS_API_KEY=None))
    with app.app_context():
        for uid in (1,2,3,4):
            db.session.add(User(id=uid,username=f'user{uid}',password_hash='unused',is_confirmed=uid!=3,
                                email=f'user{uid}@example.invalid',surname='Fixture',name='Profile',gender='M'))
        db.session.flush()
        original = Tree(name='Исходное дерево',user_id=1)
        db.session.add(original)
        db.session.flush()
        assert original.id==1
        db.session.add_all([TreePermission(user_id=1,tree_id=original.id,role='owner'),
                            TreePermission(user_id=2,tree_id=original.id,role='viewer'),
                            Person(tree_id=original.id,surname='Old',name='Protected',gender='M'),
                            Invite(tree_id=original.id,token='synthetic-invite',role='author')])
        db.session.commit()
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def browser(app, uid, tree_id=None):
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = str(uid)
        if tree_id is not None:
            state['active_tree_id'] = tree_id
    return client


def create(client, name, **extra):
    return client.post('/tree/new',data=dict(name=name,confirmed='yes',**extra))


def own_new_id(app, uid, name):
    with app.app_context():
        return Tree.query.filter_by(user_id=uid,name=name).one().id


def test_private_empty_tree_selection_and_default_behavior(additional_app):
    owner=browser(additional_app,1,1)
    viewer=browser(additional_app,2,1)
    unconfirmed=browser(additional_app,3)
    without_tree=browser(additional_app,4)
    assert additional_app.test_client().get('/tree/new').status_code==302
    assert unconfirmed.get('/tree/new').status_code==403
    assert create(unconfirmed,'Not allowed').status_code==403
    assert owner.get('/tree/new').status_code==200
    assert owner.head('/tree/new').status_code==200
    assert viewer.get('/tree/new').status_code==200
    assert without_tree.get('/tree/new').status_code==200  # no active tree is required
    with additional_app.app_context():
        assert Tree.query.count()==1 and Person.query.count()==1

    # Ignore forged identity/target fields: the server's signed-in user owns it.
    response=create(owner,'  Новая   ветвь ',user_id='2',tree_id='1')
    assert response.status_code==302
    tree_id=own_new_id(additional_app,1,'Новая ветвь')
    assert response.location==f'/tree?tree_context={tree_id}'
    with owner.session_transaction() as state:
        assert state['active_tree_id']==tree_id
    with additional_app.app_context():
        assert TreePermission.query.filter_by(tree_id=tree_id).count()==1
        assert TreePermission.query.filter_by(tree_id=tree_id,user_id=1,role='owner').count()==1
        assert Person.query.filter_by(tree_id=tree_id).count()==0  # no profile person silently copied
        assert Invite.query.filter_by(tree_id=tree_id).count()==0
        assert Activity.query.filter_by(tree_id=tree_id,user_id=1,action=CREATION_EVENT).count()==1
        assert Person.query.filter_by(tree_id=1,surname='Old',name='Protected').count()==1
        assert Invite.query.filter_by(tree_id=1,token='synthetic-invite').count()==1
    page=owner.get(response.location)
    assert 'Новая ветвь' in page.text and 'Old Protected' not in page.text
    assert f'/tree/import/gedcom?tree_context={tree_id}' in page.text
    assert viewer.post('/tree/switch',data={'tree_id':tree_id}).status_code==403
    # A directly forged active tree id falls back to the actual live permission.
    with viewer.session_transaction() as state:
        state['active_tree_id']=tree_id
    assert viewer.get('/tree/data').json['persons'][0]['surname']=='Old'
    assert viewer.get(f'/tree/import/gedcom?tree_context={tree_id}').status_code==403

    assert owner.post('/tree/switch',data={'tree_id':1}).status_code==302
    duplicate=create(owner,'НОВАЯ   ВЕТВЬ')
    assert duplicate.status_code==409 and 'уже есть дерево' in duplicate.text
    with owner.session_transaction() as state:
        assert state['active_tree_id']==1
    assert owner.post('/tree/personal').status_code==302
    with owner.session_transaction() as state:
        assert state['active_tree_id']==1
    assert create(viewer,'Новая ветвь').status_code==302  # same name in another account permitted
    viewer_tree=own_new_id(additional_app,2,'Новая ветвь')
    assert viewer_tree!=tree_id
    assert owner.post('/tree/switch',data={'tree_id':viewer_tree}).status_code==403
    assert viewer.post('/tree/personal').status_code==302
    with viewer.session_transaction() as state:
        assert state['active_tree_id']==viewer_tree
    assert create(without_tree,'Пустое личное дерево').status_code==302
    with additional_app.app_context():
        assert Tree.query.count()==4 and Person.query.count()==1
        assert TreePermission.query.filter_by(tree_id=1,user_id=2,role='viewer').count()==1
        assert TreePermission.query.filter_by(tree_id=tree_id,user_id=2).count()==0


def test_validation_rate_and_owned_cap(additional_app):
    owner=browser(additional_app,1,1)
    for name in ('', '  ', 'a'*201, 'Bad\x00Name', 'Wrong\u202eMark'):
        assert create(owner,name).status_code==400
    assert owner.post('/tree/new',data={'name':'No confirmation'}).status_code==400
    assert owner.post('/tree/new',data={'name':['A','B'],'confirmed':'yes'}).status_code==400
    assert owner.post('/tree/new',data={'name':'a'*17000,'confirmed':'yes'}).status_code==413
    with additional_app.app_context():
        assert Tree.query.count()==1 and Activity.query.filter_by(action=CREATION_EVENT).count()==0
    for i in range(MAX_CREATIONS_PER_MINUTE):
        assert create(owner,f'Личное дерево {i}').status_code==302
    limited=create(owner,'Превышение частоты')
    assert limited.status_code==429 and limited.headers['Retry-After']=='60'
    with additional_app.app_context():
        Activity.query.filter_by(user_id=1,action=CREATION_EVENT).update({
            Activity.created_at:utc_now()-timedelta(minutes=2)})
        db.session.commit()
    assert create(owner,'После интервала').status_code==302
    with additional_app.app_context():
        count=Tree.query.filter_by(user_id=1).count()
        for i in range(MAX_OWNED_TREES-count):
            tree=Tree(name=f'Legacy synthetic {i}',user_id=1)
            db.session.add(tree)
            db.session.flush()
            db.session.add(TreePermission(user_id=1,tree_id=tree.id,role='owner'))
        db.session.commit()
    assert create(owner,'Сверх предела').status_code==409
    assert owner.post('/tree/personal').status_code==302
    assert 'Исходное дерево' in owner.get('/tree').text
    with additional_app.app_context():
        assert Tree.query.filter_by(user_id=1).count()==MAX_OWNED_TREES
        assert Person.query.count()==1


def test_failed_owner_grant_rolls_back_whole_tree(additional_app):
    owner=browser(additional_app,1,1)

    def fail(_mapper,_conn,target):
        if target.user_id==1 and target.tree_id!=1:
            raise IntegrityError('synthetic grant failure',{},RuntimeError('test-only'))

    event.listen(TreePermission,'before_insert',fail)
    try:
        assert create(owner,'Grant failure').status_code==409
    finally:
        event.remove(TreePermission,'before_insert',fail)
    with owner.session_transaction() as state:
        assert state['active_tree_id']==1
    with additional_app.app_context():
        assert Tree.query.filter_by(name='Grant failure').count()==0
        assert Tree.query.count()==1
        assert Person.query.count()==1
        assert TreePermission.query.count()==2
        assert Activity.query.filter_by(action=CREATION_EVENT).count()==0


def test_concurrent_duplicate_submit_serialized(additional_app):
    barrier=Barrier(2)
    def send():
        owner=browser(additional_app,1,1)
        barrier.wait(timeout=10)
        return create(owner,'Одно новое дерево').status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(send) for _ in range(2)]
        statuses=[future.result(timeout=30) for future in futures]
    assert sorted(statuses)==[302,409]
    with additional_app.app_context():
        tree=Tree.query.filter_by(user_id=1,name='Одно новое дерево').one()
        assert TreePermission.query.filter_by(tree_id=tree.id,user_id=1,role='owner').count()==1
        assert Activity.query.filter_by(tree_id=tree.id,action=CREATION_EVENT).count()==1
        assert Tree.query.count()==2 and Person.query.count()==1


def upload(client, tree_id, action, token=None):
    data={'action':action,'tree_context':str(tree_id),'gedcom_file':(io.BytesIO(GEDCOM),'synthetic.ged')}
    if token:
        data.update(preview_token=token,confirmed='yes')
    return client.post('/tree/import/gedcom',data=data,content_type='multipart/form-data')


def test_same_gedcom_imported_once_in_each_explicit_new_tree(additional_app):
    owner=browser(additional_app,1,1)
    assert create(owner,'Первая отдельная ветвь').status_code==302
    a=own_new_id(additional_app,1,'Первая отдельная ветвь')
    preview=upload(owner,a,'preview')
    assert preview.status_code==200 and 'Предварительный просмотр' in preview.text
    token=re.search(r'name="preview_token" value="([^"]+)"',preview.text)[1]
    with additional_app.app_context():
        assert Person.query.count()==1 and GedcomImportReceipt.query.count()==0
    assert create(owner,'Вторая отдельная ветвь').status_code==302
    b=own_new_id(additional_app,1,'Вторая отдельная ветвь')
    assert upload(owner,a,'confirm',token).status_code==409  # old tab / different active tree
    assert upload(owner,b,'confirm',token).status_code==409  # token itself bound to original tree
    preview_b=upload(owner,b,'preview')
    assert preview_b.status_code==200
    token_b=re.search(r'name="preview_token" value="([^"]+)"',preview_b.text)[1]
    assert upload(owner,b,'confirm',token_b).status_code==302
    assert upload(owner,b,'confirm',token_b).status_code==409
    assert owner.post('/tree/switch',data={'tree_id':a}).status_code==302
    assert upload(owner,a,'confirm',token).status_code==302
    assert upload(owner,a,'confirm',token).status_code==409
    with additional_app.app_context():
        assert GedcomImportReceipt.query.count()==2
        for tree_id in (a,b):
            assert Person.query.filter_by(tree_id=tree_id).count()==2
            child=Person.query.filter_by(tree_id=tree_id,name='Child').one()
            parent=Person.query.filter_by(tree_id=tree_id,name='Parent').one()
            assert child.father_id==parent.id
        assert Person.query.filter_by(tree_id=1).count()==1
        assert Person.query.filter_by(tree_id=1,surname='Old',name='Protected').count()==1
        assert TreePermission.query.filter_by(user_id=2,tree_id=a).count()==0
        assert TreePermission.query.filter_by(user_id=2,tree_id=b).count()==0
