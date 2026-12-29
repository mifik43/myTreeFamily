"""Large directory and cross-page parent selection in a real HTTPS mobile browser."""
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
os.environ.update(SECRET_KEY='synthetic-directory-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-directory-browser-') as tmp:
        temp=Path(tmp); cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost',
                        '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='directory-browser-only',
            WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None))
        password='synthetic-browser-only-pass'
        with app.app_context():
            owner=User(username='directory-owner',password_hash=generate_password_hash(password),is_confirmed=True,email='owner@example.invalid')
            viewer=User(username='directory-viewer',password_hash=generate_password_hash(password),is_confirmed=True,email='viewer@example.invalid')
            for user in (owner,viewer):
                user.account=Account(verified_email=user.email)
            db.session.add_all([owner,viewer]);db.session.flush()
            tree=Tree(name='Synthetic directory',user_id=owner.id);db.session.add(tree);db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'),TreePermission(user_id=viewer.id,tree_id=tree.id,role='viewer')])
            for n in range(1,111):
                db.session.add(Person(tree_id=tree.id,surname='Fixture',name=f'Child{n:03}',gender='M',birth_year=1990))
            parent=Person(tree_id=tree.id,surname='Fixture',name='ZParent',gender='M',birth_year=1960)
            db.session.add(parent);db.session.flush();parent_id=parent.id;tree_id=tree.id
            first=Person.query.filter_by(tree_id=tree_id,name='Child001').one();first_id=first.id
            db.session.commit()
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with sync_playwright() as pw:
                args={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=pw.chromium.launch(**args)
                def login(username):
                    ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':390,'height':844})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page=ctx.new_page();page.goto(base+'/login');page.locator('[name=username]').fill(username);page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click();expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'));page.goto(base+'/tree')
                    return ctx,page
                ctx,page=login('directory-owner')
                expect(page.locator('table.people tbody tr')).to_have_count(50)
                expect(page.get_by_text('Страница 1 из 3')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                page.get_by_role('checkbox',name='Выбрать все на странице').check()
                expect(page.locator('#selected-count')).to_have_text('Выбрано · 50')
                page.get_by_role('checkbox',name='Выбрать все на странице').uncheck()
                page.locator(f'input[name=person_ids][value="{first_id}"]').check()
                expect(page.locator('#parent-search')).to_be_visible()
                page.locator('#parent-search').fill('ZParent');page.locator('#parent-search-button').click()
                expect(page.locator('#parent-search-status')).to_have_text('Показано 1 из 1.')
                page.locator('#parent-choice').select_option(str(parent_id))
                page.once('dialog',lambda dialog:dialog.accept())
                page.get_by_role('button',name='Назначить родителя').click()
                with app.app_context():
                    assert db.session.get(Person,first_id).father_id==parent_id
                page.get_by_role('link',name='Далее →').click();expect(page.get_by_text('Страница 2 из 3')).to_be_visible()
                expect(page.locator('table.people tbody tr')).to_have_count(50)
                page.get_by_role('link',name='Далее →').click();expect(page.get_by_text('Страница 3 из 3')).to_be_visible()
                expect(page.locator('table.people tbody tr')).to_have_count(11)
                page.get_by_role('spinbutton',name='Номер страницы').fill('1');page.get_by_role('button',name='Перейти').click()
                expect(page.locator('table.people tbody tr')).to_have_count(50)
                page.get_by_role('searchbox',name='Поиск по ФИО').fill('ZParent');page.get_by_role('button',name='Искать').click()
                expect(page.locator('table.people tbody tr')).to_have_count(1)
                ctx.close()
                viewer_ctx,viewer_page=login('directory-viewer')
                expect(viewer_page.locator('table.people tbody tr')).to_have_count(50)
                expect(viewer_page.locator('#select-all')).to_have_count(0)
                assert viewer_page.locator('table.people tbody tr').first.locator('td').first.evaluate("e=>getComputedStyle(e).position")!='absolute'
                assert viewer_page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                viewer_ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: 390px directory pagination, cross-page parent picker, real bulk update, viewer mobile layout.')


if __name__=='__main__':
    main()
