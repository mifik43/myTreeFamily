"""Two authenticated browsers cannot silently overwrite a newer profile edit."""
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
            db.session.add(CardPrivacy(person_id=pid,audiences={'notes':[],'contacts':[]}));db.session.commit()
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
                owner_ctx,owner_page=login('edit-owner',1280)
                editor_ctx,editor_page=login('edit-editor',390)
                assert editor_page.locator('[name=extra_info]').count()==0
                assert 'Hidden synthetic note' not in editor_page.content()
                owner_page.locator('[name=birth_city]').fill('Saved by owner')
                owner_page.get_by_role('button',name='Сохранить',exact=True).click();expect(owner_page).to_have_url(base+f'/person/{pid}')
                editor_page.locator('[name=birth_city]').fill('Stale editor draft')
                editor_page.locator('[name=photos]').set_input_files({'name':'stale.jpg','mimeType':'image/jpeg','buffer':b'synthetic'})
                with editor_page.expect_response(lambda response:response.request.method=='POST' and response.url==base+path) as pending:
                    editor_page.get_by_role('button',name='Сохранить',exact=True).click()
                assert pending.value.status==409
                expect(editor_page.get_by_role('heading',name='Карточка изменилась')).to_be_visible()
                expect(editor_page.get_by_text('Saved by owner',exact=True)).to_be_visible()
                expect(editor_page.get_by_text('Stale editor draft',exact=True)).to_be_visible()
                assert 'Hidden synthetic note' not in editor_page.content() and 'Hidden contact' not in editor_page.content()
                assert editor_page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                with app.app_context():
                    assert db.session.get(Person,pid).birth_city=='Saved by owner'
                    assert Photo.query.count()==0 and AuditLog.query.filter_by(person_id=pid,action='update').count()==1
                assert not list((temp/'uploads').glob('*'))
                editor_page.get_by_role('link',name='Открыть актуальную форму').click()
                expect(editor_page.locator('[name=birth_city]')).to_have_value('Saved by owner')
                editor_page.locator('[name=birth_city]').fill('Reviewed editor update')
                editor_page.get_by_role('button',name='Сохранить',exact=True).click();expect(editor_page).to_have_url(base+f'/person/{pid}')
                with app.app_context():
                    assert db.session.get(Person,pid).birth_city=='Reviewed editor update'
                    assert db.session.get(Person,pid).extra_info=='Hidden synthetic note'
                owner_ctx.close();editor_ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: two HTTPS editor sessions, stale mobile form conflict, no upload/audit overwrite, safe recovery and private notes.')


if __name__=='__main__':
    main()
