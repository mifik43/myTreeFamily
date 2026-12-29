"""Two authenticated browsers cannot overwrite or delete a newer marriage record."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from datetime import date
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-edit-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, AuditLog, CardPrivacy, Marriage, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-edit-browser-') as tmp:
        temp=Path(tmp);cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost',
                        '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='edit-browser-only',
            WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None))
        password='browser-synthetic-pass'
        with app.app_context():
            owner=User(username='edit-owner',password_hash=generate_password_hash(password),is_confirmed=True,email='owner@example.invalid')
            editor=User(username='edit-editor',password_hash=generate_password_hash(password),is_confirmed=True,email='editor@example.invalid')
            for user in (owner,editor):user.account=Account(verified_email=user.email)
            db.session.add_all([owner,editor]);db.session.flush()
            tree=Tree(name='Synthetic shared family',user_id=owner.id);db.session.add(tree);db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'),TreePermission(user_id=editor.id,tree_id=tree.id,role='editor')])
            person=Person(tree_id=tree.id,surname='Fixture',name='Parent',gender='M',birth_year=1980,extra_info='Hidden synthetic note',social_vk='Hidden contact')
            spouse=Person(tree_id=tree.id,surname='Fixture',name='Spouse',gender='F',birth_year=1981)
            db.session.add_all([person,spouse]);db.session.flush();pid,spouse_id=person.id,spouse.id
            child=Person(tree_id=tree.id,surname='Fixture',name='Child',gender='M',father_id=pid,mother_id=spouse_id)
            marriage=Marriage(husband_id=pid,wife_id=spouse_id,marriage_date=date(2000,1,1))
            db.session.add_all([child,marriage,CardPrivacy(person_id=pid,audiences={'notes':[],'contacts':[]})]);db.session.flush();cid,mid=child.id,marriage.id
            db.session.commit()
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path=f'/person/{pid}'
        action=path+f'/marriage/{mid}'
        try:
            with sync_playwright() as pw:
                args={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=pw.chromium.launch(**args)
                def login(username,width):
                    ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':width,'height':844})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page=ctx.new_page();page.goto(base+'/login');page.locator('[name=username]').fill(username);page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click();expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'));page.goto(base+path)
                    return ctx,page
                owner_ctx,owner_page=login('edit-owner',1280)
                editor_ctx,editor_page=login('edit-editor',390)
                def open_form(page):
                    page.get_by_role('link',name='Родственники',exact=True).click()
                    form=page.locator(f'form[action="{action}"]')
                    if not form.is_visible(): page.get_by_text('Изменить запись о браке',exact=True).click()
                    expect(form.locator('[name=marriage_date]')).to_be_visible()
                    return form
                owner_form,editor_form=open_form(owner_page),open_form(editor_page)
                expect(owner_form.locator('[name=marriage_date]')).to_have_value('2000-01-01')
                owner_form.locator('[name=marriage_date]').fill('2001-02-03')
                owner_form.get_by_role('button',name='Сохранить даты').click();expect(owner_page).to_have_url(base+path)
                editor_form.locator('[name=marriage_date]').fill('2002-03-04')
                with editor_page.expect_response(lambda response:response.request.method=='POST' and response.url==base+action) as pending:
                    editor_form.get_by_role('button',name='Сохранить даты').click()
                assert pending.value.status==409
                expect(editor_page.get_by_role('heading',name='Брак изменился')).to_be_visible()
                expect(editor_page.get_by_text('2001-02-03',exact=True)).to_be_visible()
                expect(editor_page.get_by_text('2002-03-04',exact=True)).to_be_visible()
                assert 'Hidden synthetic note' not in editor_page.content() and 'Hidden contact' not in editor_page.content()
                assert editor_page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                with app.app_context():
                    assert db.session.get(Marriage,mid).marriage_date==date(2001,2,3)
                    assert AuditLog.query.filter_by(action='relationship').count()==2
                # The owner's just-refreshed form will become stale again when
                # the editor reviews and saves a fresh version.
                owner_form=open_form(owner_page)
                editor_page.get_by_role('link',name='Открыть актуальную запись').click()
                editor_form=open_form(editor_page)
                expect(editor_form.locator('[name=marriage_date]')).to_have_value('2001-02-03')
                editor_form.locator('[name=marriage_date]').fill('2003-04-05')
                editor_form.get_by_role('button',name='Сохранить даты').click();expect(editor_page).to_have_url(base+path)
                owner_page.on('dialog',lambda dialog:dialog.accept())
                with owner_page.expect_response(lambda response:response.request.method=='POST' and response.url==base+action) as pending:
                    owner_form.get_by_role('button',name='Удалить брак').click()
                assert pending.value.status==409
                expect(owner_page.get_by_text('Брак не удалён.',exact=False)).to_be_visible()
                with app.app_context():
                    assert db.session.get(Marriage,mid).marriage_date==date(2003,4,5)
                    assert db.session.get(Person,cid).father_id==pid and db.session.get(Person,cid).mother_id==spouse_id
                owner_page.get_by_role('link',name='Открыть актуальную запись').click()
                owner_form=open_form(owner_page)
                expect(owner_form.locator('[name=marriage_date]')).to_have_value('2003-04-05')
                owner_form.get_by_role('button',name='Удалить брак').click();expect(owner_page).to_have_url(base+path)
                with app.app_context():
                    assert db.session.get(Marriage,mid) is None
                    child=db.session.get(Person,cid);assert child.father_id==pid and child.mother_id==spouse_id
                    assert AuditLog.query.filter_by(action='relationship').count()==6
                owner_ctx.close();editor_ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: two real HTTPS sessions, stale mobile marriage date conflict and reviewed retry, stale delete rejected, fresh delete preserves children and private data.')


if __name__=='__main__':
    main()
