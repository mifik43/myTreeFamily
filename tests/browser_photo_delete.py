"""Mobile HTTPS editor retains the draft and file selection while deleting a picture."""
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
from models import Account, AuditLog, CardPrivacy, Person, Photo, Tree, TreePermission, User, db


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
            person=Person(tree_id=tree.id,surname='Fixture',name='Person',gender='M',birth_year=1980,birth_city='Original city',extra_info='Hidden synthetic note',social_vk='Hidden contact')
            db.session.add(person);db.session.flush();pid=person.id
            db.session.add(CardPrivacy(person_id=pid,audiences={'notes':[],'contacts':[]}))
            person.photo='original.png';db.session.add(Photo(person_id=pid,filename=person.photo));db.session.commit()
            photo_id=Photo.query.one().id
            uploads=temp/'uploads';uploads.mkdir(exist_ok=True)
            Image.new('RGB',(16,16),'blue').save(uploads/'original.png')
            Image.new('RGB',(18,18),'green').save(temp/'draft.png')
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path=f'/person/{pid}/edit'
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
                    expect(page.locator('[name=birth_city]')).to_have_value('Original city')
                    return ctx,page
                ctx,page=login('edit-editor',390)
                page.on('dialog',lambda dialog:dialog.accept())
                assert page.locator('[name=extra_info]').count()==0
                page.locator('[name=birth_city]').fill('Mobile unsaved draft')
                page.locator('[name=photos]').set_input_files(temp/'draft.png')
                first_token=page.locator('[name=edit_token]').input_value()
                path_delete=f'/person/{pid}/photo/{photo_id}/delete'
                # Exercise a genuine rejected POST before the valid one. The
                # editor keeps the form and file; the DB/file are unchanged.
                old_context=page.locator('[name=tree_context]').input_value()
                page.locator('[name=tree_context]').evaluate("el => el.value='99999'")
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+path_delete) as pending:
                    page.get_by_role('button',name='Удалить снимок 1').click()
                assert pending.value.status==409
                expect(page.locator('#photo-delete-status')).to_contain_text('Удаление не подтверждено')
                expect(page.locator('[name=birth_city]')).to_have_value('Mobile unsaved draft')
                assert page.locator('[name=photos]').evaluate('el => el.files[0].name')=='draft.png'
                assert (uploads/'original.png').exists()
                page.locator('[name=tree_context]').evaluate('(el, value) => el.value=value',old_context)
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+path_delete) as pending:
                    page.get_by_role('button',name='Удалить снимок 1').click()
                assert pending.value.status==204
                expect(page.locator('#photo-delete-status')).to_contain_text('Снимок удалён')
                expect(page.locator('[data-edit-photo]')).to_have_count(0)
                expect(page).to_have_url(base+path)
                expect(page.locator('[name=birth_city]')).to_have_value('Mobile unsaved draft')
                assert page.locator('[name=photos]').evaluate('el => el.files[0].name')=='draft.png'
                assert page.locator('[name=edit_token]').input_value()==first_token
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                assert not (uploads/'original.png').exists()
                with app.app_context():
                    assert db.session.get(Person,pid).birth_city=='Original city'
                    assert Photo.query.count()==0 and db.session.get(Person,pid).photo is None
                page.get_by_role('button',name='Сохранить',exact=True).click();expect(page).to_have_url(base+f'/person/{pid}')
                with app.app_context():
                    person=db.session.get(Person,pid)
                    assert person.birth_city=='Mobile unsaved draft'
                    assert person.extra_info=='Hidden synthetic note'
                    assert Photo.query.count()==1 and person.photo==Photo.query.one().filename
                    assert (uploads/person.photo).exists()
                ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: real mobile HTTPS photo deletion, rejected request preserves draft/file, successful removal preserves draft/file, subsequent save and privacy.')


if __name__=='__main__':
    main()
