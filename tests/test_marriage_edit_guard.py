"""Stale or concurrent marriage edits must not overwrite dates or delete newer records."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import re
from threading import Barrier

from models import AuditLog, Marriage, Person, TreePermission, db
from test_edit_guard import edit_app, client


def fixture(app):
    with app.app_context():
        db.session.get(Person,2).gender='F'
        db.session.add_all([Person(id=4,tree_id=1,surname='Fixture',name='Child',gender='M',father_id=1,mother_id=2),
                            Person(id=5,tree_id=1,surname='Fixture',name='Other spouse',gender='F')]);db.session.flush()
        db.session.add_all([Marriage(id=1,husband_id=1,wife_id=2,marriage_date=date(2000,1,1)),
                            Marriage(id=2,husband_id=1,wife_id=5,marriage_date=date(2010,1,1))]);db.session.commit()


def token(browser,mid=1,pid=1,required=True):
    page=browser.get(f'/person/{pid}')
    assert page.status_code==200
    form=re.search(r'<form[^>]*action="/person/'+str(pid)+r'/marriage/'+str(mid)+r'"[^>]*>(.*?)</form>',page.text,re.S)
    assert form
    match=re.search(r'name="marriage_token" value="([^"]+)"',form[1])
    if required: assert match
    return match[1] if match else 'baseline-no-token'


def payload(value,**overrides):
    return {**dict(tree_context=1,marriage_token=value,action='save',marriage_date='2000-01-01',divorce_date=''),**overrides}


def test_stale_edit_and_delete_preserve_latest_dates(edit_app):
    fixture(edit_app)
    owner,editor=client(edit_app,1),client(edit_app,2); path='/person/1/marriage/1'
    first,second=token(owner,required=False),token(editor,required=False)
    assert owner.post(path,data=payload(first,marriage_date='2001-02-03')).status_code==302
    stale=editor.post(path,data=payload(second,marriage_date='2002-03-04'))
    assert stale.status_code==409
    assert len(first)==len(second)==64 and first!=second
    assert 'Брак изменился' in stale.text and '2001-02-03' in stale.text and '2002-03-04' in stale.text
    assert 'Owner secret' not in stale.text and 'Hidden contact' not in stale.text
    stale_delete=editor.post(path,data=payload(second,action='delete'))
    assert stale_delete.status_code==409 and 'Брак не удалён' in stale_delete.text
    with edit_app.app_context():
        assert db.session.get(Marriage,1).marriage_date==date(2001,2,3)
        assert AuditLog.query.filter_by(action='relationship').count()==2
    fresh=token(editor)
    assert editor.post(path,data=payload(fresh,action='delete')).status_code==302
    with edit_app.app_context():
        assert db.session.get(Marriage,1) is None and db.session.get(Marriage,2) is not None
        child=db.session.get(Person,4);assert child.father_id==1 and child.mother_id==2
        assert AuditLog.query.filter_by(action='relationship').count()==4


def test_concurrent_marriage_updates_have_one_winner(edit_app):
    fixture(edit_app)
    owner,editor=client(edit_app,1),client(edit_app,2);path='/person/1/marriage/1'
    first,second=token(owner),token(editor);barrier=Barrier(2)
    def save(browser,t,value):
        barrier.wait();return browser.post(path,data=payload(t,marriage_date=value)).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(save,owner,first,'2001-02-03');b=pool.submit(save,editor,second,'2002-03-04')
        assert sorted((a.result(),b.result()))==[302,409]
    with edit_app.app_context():
        assert db.session.get(Marriage,1).marriage_date in (date(2001,2,3),date(2002,3,4))
        assert AuditLog.query.filter_by(action='relationship').count()==2


def test_marriage_token_actor_record_scope_and_role(edit_app):
    fixture(edit_app)
    owner,editor=client(edit_app,1),client(edit_app,2);path='/person/1/marriage/1'
    own=token(owner);shared=token(editor)
    assert editor.post(path,data=payload(own)).status_code==409
    assert owner.post('/person/1/marriage/2',data=payload(own)).status_code==409
    assert owner.post(path,data=payload('bad')).status_code==409
    assert owner.post(path,data=payload(own,tree_context=2)).status_code==409
    assert client(edit_app,2,tree=2).post(path,data=payload(shared,tree_context=2)).status_code==404
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).update({'role':'author'});db.session.commit()
    assert editor.post(path,data=payload(shared)).status_code==403
    with edit_app.app_context():
        assert db.session.get(Marriage,1).marriage_date==date(2000,1,1)
        assert AuditLog.query.filter_by(action='relationship').count()==0
