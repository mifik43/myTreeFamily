"""Mobile document draft preserves linked relatives and privacy through validation errors."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from PIL import Image
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-edit-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Activity, Document, Person, Tree, TreePermission, User, db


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
            person=Person(tree_id=tree.id,surname='Fixture',name='Owner',gender='M',birth_year=1980)
            relative=Person(tree_id=tree.id,surname='Fixture',name='Sibling',gender='F',birth_year=1982)
            db.session.add_all([person,relative]);db.session.flush();pid,relative_id=person.id,relative.id
            tree_id=tree.id;db.session.commit()
            Image.new('RGB',(16,16),'blue').save(temp/'valid.png')
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path=f'/tree/documents/new?person={pid}'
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
                ctx,page=login('edit-owner',390)
                editor_ctx,editor_page=login('edit-editor',1280)
                title=page.locator('[name=title]');vis=page.locator('[name=visibility]')
                owner_box=page.locator(f'[name=person_ids][value="{pid}"]')
                relative_box=page.locator(f'[name=person_ids][value="{relative_id}"]')
                save=page.get_by_role('button',name='Сохранить документ',exact=True)
                title.fill('Synthetic family document')
                page.locator('[name=category]').select_option('archive')
                page.locator('[name=description]').fill('Mobile draft description')
                page.locator('[name=source]').fill('Synthetic archive')
                vis.select_option('tree');owner_box.check();relative_box.check()
                page.locator('[name=file]').set_input_files({'name':'bad.png','mimeType':'image/png','buffer':b'invalid image'})
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+path) as pending:
                    save.click()
                assert pending.value.status==200
                expect(page.get_by_text('Выберите файл заново.',exact=False)).to_be_visible()
                expect(title).to_have_value('Synthetic family document')
                expect(page.locator('[name=description]')).to_have_value('Mobile draft description')
                expect(page.locator('[name=source]')).to_have_value('Synthetic archive')
                expect(vis).to_have_value('tree');expect(owner_box).to_be_checked();expect(relative_box).to_be_checked()
                assert page.locator('[name=file]').evaluate('el => el.files.length')==0
                with app.app_context():
                    assert Document.query.count()==0 and Activity.query.filter_by(tree_id=tree_id,kind='files').count()==0
                page.locator('[name=file]').set_input_files(temp/'valid.png')
                save.click();expect(page).to_have_url(base+'/tree/documents')
                with app.app_context():
                    doc=Document.query.one();doc_id=doc.id
                    assert not doc.private and {p.id for p in doc.people}=={pid,relative_id}
                edit_path=f'/tree/documents/{doc_id}/edit'
                page.goto(base+edit_path);editor_page.goto(base+edit_path)
                expect(editor_page.locator('[name=title]')).to_have_value('Synthetic family document')
                title.fill('   ');vis.select_option('private');owner_box.uncheck();relative_box.uncheck()
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+edit_path) as pending:
                    save.click()
                assert pending.value.status==200
                expect(page.get_by_text('Проверьте название, категорию и описание.',exact=True)).to_be_visible()
                expect(vis).to_have_value('private');expect(owner_box).not_to_be_checked();expect(relative_box).not_to_be_checked()
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                with app.app_context():
                    doc=Document.query.one(); assert not doc.private and {p.id for p in doc.people}=={pid,relative_id}
                title.fill('Corrected private document');save.click();expect(page).to_have_url(base+'/tree/documents')
                with app.app_context():
                    doc=Document.query.one(); assert doc.private and not doc.people
                    assert Activity.query.filter_by(tree_id=tree_id,kind='files').count()==2
                response=editor_page.goto(base+edit_path);assert response.status==404
                response=editor_page.goto(base+f'/tree/documents/{doc_id}/file');assert response.status==404
                ctx.close();editor_ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: real mobile HTTPS document upload retry, linked relatives and draft preserved, private visibility and explicit empty links retained through validation failure, editor cannot access private document.')


if __name__=='__main__':
    main()
