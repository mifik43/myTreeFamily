"""Mobile audio upload failures retain the local recording, preview and draft."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
import wave
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-edit-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Activity, Memory, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-edit-browser-') as tmp:
        temp=Path(tmp);cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost',
                        '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='edit-browser-only',
            WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None,AUDIO_LIMIT=2048))
        password='browser-synthetic-pass'
        with app.app_context():
            owner=User(username='edit-owner',password_hash=generate_password_hash(password),is_confirmed=True,email='owner@example.invalid')
            editor=User(username='edit-editor',password_hash=generate_password_hash(password),is_confirmed=True,email='editor@example.invalid')
            for user in (owner,editor):user.account=Account(verified_email=user.email)
            db.session.add_all([owner,editor]);db.session.flush()
            tree=Tree(name='Synthetic shared family',user_id=owner.id);db.session.add(tree);db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'),TreePermission(user_id=editor.id,tree_id=tree.id,role='editor')])
            person=Person(tree_id=tree.id,surname='Fixture',name='Relative',gender='M',birth_year=1980)
            db.session.add(person);db.session.flush();pid,tree_id=person.id,tree.id;db.session.commit()
            with wave.open(str(temp/'fixture.wav'),'wb') as sound:
                sound.setparams((1,2,8000,0,'NONE',''));sound.writeframes(b'\x00\x00'*800)
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path='/tree/audio'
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
                page.get_by_text('＋ Записать или загрузить воспоминание',exact=True).click()
                form=page.locator('#memory-form');file=form.locator('#recording');save=form.locator('#save-memory')
                form.locator('[name=person]').select_option(str(pid))
                form.locator('[name=title]').fill('Mobile audio draft')
                form.locator('[name=description]').fill('Draft description')
                file.set_input_files({'name':'invalid.wav','mimeType':'audio/wav','buffer':b'invalid audio'})
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+path) as pending:
                    save.click()
                # The original form navigated away on rejection, emptying the
                # local File selection. Check that the selected bytes survived.
                assert file.evaluate('el => el.files.length')==1
                assert pending.value.status==422
                expect(form.locator('[name=title]')).to_have_value('Mobile audio draft')
                expect(form.locator('[name=description]')).to_have_value('Draft description')
                expect(form.locator('#record-status')).to_contain_text('Не удалось прочитать')
                expect(form.locator('#download-local')).to_be_visible()
                with app.app_context(): assert Memory.query.count()==0
                file.set_input_files({'name':'oversize.wav','mimeType':'audio/wav','buffer':b'0'*3000})
                requested=[];page.on('request',lambda req:requested.append(req.url) if req.method=='POST' else None)
                save.click();expect(form.locator('#record-status')).to_contain_text('Слишком большой файл')
                assert file.evaluate('el => el.files[0].size')==3000 and not requested
                file.set_input_files(temp/'fixture.wav')
                with page.expect_download() as downloading:
                    form.locator('#download-local').click()
                assert downloading.value.suggested_filename=='fixture.wav'
                # The response may be lost after a real upload; simulate a
                # failed network reply without sending any synthetic data twice.
                held=[]
                def fail(route):
                    if route.request.method=='POST': held.append(route)
                    else: route.continue_()
                page.route(base+path,fail)
                with page.expect_request(lambda request:request.method=='POST' and request.url==base+path):
                    save.click()
                expect(form.locator('[name=title]')).to_be_disabled()
                expect(form.locator('[name=description]')).to_be_disabled()
                expect(form.locator('[name=person]')).to_be_disabled()
                expect(file).to_be_disabled()
                assert len(held)==1
                held[0].fulfill(status=500,content_type='text/plain',body='synthetic failure')
                expect(form.locator('#record-status')).to_contain_text('Сохранение не подтверждено')
                expect(save).to_be_disabled()
                expect(form.locator('[name=person]')).to_be_enabled()
                assert form.locator('#check-memory-list').get_attribute('href').endswith(f'?person={pid}')
                assert file.evaluate('el => el.files[0].name')=='fixture.wav'
                expect(form.locator('[name=title]')).to_have_value('Mobile audio draft')
                page.unroute(base+path,fail)
                form.locator('#retry-memory').click();expect(save).not_to_be_disabled()
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+path) as pending:
                    save.click()
                assert pending.value.status==201
                expect(page).to_have_url(base+f'/tree/audio?person={pid}')
                expect(page.get_by_role('heading',name='Mobile audio draft')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                with app.app_context():
                    item=Memory.query.one();assert item.person_id==pid and item.description=='Draft description'
                    assert (temp/'audio'/item.filename).is_file()
                    assert Activity.query.filter_by(tree_id=tree_id,kind='files').count()==1
                ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: mobile HTTPS audio upload retains invalid/oversize/uncertain file and draft, local copy download, explicit retry, successful verified save.')


if __name__=='__main__':
    main()
