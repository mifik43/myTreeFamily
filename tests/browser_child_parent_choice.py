"""Real mobile duplicate-child confirmation recovers from a stale parent picker."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-edit-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, AuditLog, Person, Marriage, Tree, TreePermission, User, db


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
            parent=Person(tree_id=tree.id,surname='Fixture',name='Parent',gender='M',birth_year=1980)
            spouse=Person(tree_id=tree.id,surname='Fixture',name='Spouse',gender='F',birth_year=1980)
            child=Person(tree_id=tree.id,surname='Child',name='Duplicate',gender='M',birth_year=2005,extra_info='Existing note')
            db.session.add_all([parent,spouse,child]);db.session.flush();pid,spouse_id,cid=parent.id,spouse.id,child.id
            marriage=Marriage(husband_id=pid,wife_id=spouse_id);db.session.add(marriage);db.session.flush();mid=marriage.id
            db.session.commit()
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path=f'/person/{pid}/add_child'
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
                ctx,page=login('edit-editor',390)
                owner_ctx,owner_page=login('edit-owner',1280)
                page.locator('[name=surname]').fill('Child')
                page.locator('[name=name]').fill('Duplicate')
                page.locator('[name=birth_date_input]').fill('4.5.2005')
                page.locator('[name=birth_notes]').fill('Draft birth note')
                page.locator('[name=birth_city]').fill('Draft city')
                page.locator('[name=extra_info]').fill('Draft private note')
                page.locator('#second-parent').select_option(str(spouse_id))
                page.get_by_role('button',name='Добавить',exact=True).click()
                expect(page.get_by_role('heading',name='Найдены возможные дубликаты')).to_be_visible()
                owner_page.goto(base+f'/person/{pid}')
                owner_page.get_by_role("link",name="Родственники",exact=True).click()
                owner_page.on('dialog',lambda dialog:dialog.accept())
                marriage_form=owner_page.locator(f'form[action="/person/{pid}/marriage/{mid}"]')
                owner_page.get_by_text("Изменить запись о браке",exact=True).click()
                marriage_form.get_by_role('button',name='Удалить брак').click()
                expect(owner_page.get_by_text('Запись о браке удалена. Связи с детьми сохранены.')).to_be_visible()
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+'/confirm_person') as pending:
                    page.get_by_role('button',name='Использовать этого человека').click()
                assert pending.value.status==409
                expect(page.locator('#second-parent-error')).to_contain_text('Повторно выберите второго родителя')
                expect(page.locator('[name=name]')).to_have_value('Duplicate')
                expect(page.locator('[name=birth_date_input]')).to_have_value('4.5.2005')
                expect(page.locator('[name=birth_notes]')).to_have_value('Draft birth note')
                expect(page.locator('[name=birth_city]')).to_have_value('Draft city')
                expect(page.locator('[name=extra_info]')).to_have_value('Draft private note')
                expect(page.locator('#second-parent')).to_have_value('')
                assert page.locator('#second-parent option').count()==2
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                assert 'Existing note' not in page.content()
                with app.app_context():
                    assert Person.query.count()==3
                    assert db.session.get(Person,cid).father_id is None and db.session.get(Person,cid).mother_id is None
                page.locator('#second-parent').select_option('unknown')
                page.get_by_role('button',name='Добавить',exact=True).click()
                expect(page.get_by_role('heading',name='Найдены возможные дубликаты')).to_be_visible()
                page.get_by_role('button',name='Использовать этого человека').click()
                expect(page).to_have_url(base+f'/person/{pid}')
                with app.app_context():
                    assert Person.query.count()==3 and Marriage.query.count()==0
                    child=db.session.get(Person,cid)
                    assert child.father_id==pid and child.mother_id is None and child.extra_info=='Existing note'
                ctx.close();owner_ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: mobile HTTPS duplicate child flow, owner removes marriage, stale choice rejected, full draft retained, explicit unknown parent resubmission, no duplicate or hidden data mutation.')


if __name__=='__main__':
    main()
