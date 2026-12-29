"""Cross-tree search rechecks stale results and keeps the original context on mobile."""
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
from models import Account, Document, Person, Tree, TreePermission, User, db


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
            tree=Tree(name='Synthetic shared family',user_id=owner.id)
            own_tree=Tree(name='Synthetic personal family',user_id=editor.id)
            db.session.add_all([tree,own_tree]);db.session.flush();tree_id,own_tree_id=tree.id,own_tree.id
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'),TreePermission(user_id=editor.id,tree_id=tree.id,role='editor'),TreePermission(user_id=editor.id,tree_id=own_tree.id,role='owner')])
            db.session.add(Person(tree_id=tree.id,surname='Fixture',name='Relative',gender='M'))
            first=Document(tree_id=tree.id,uploader_id=owner.id,filename='first.pdf',title='Synthetic shared document',category='archive',private=False)
            second=Document(tree_id=tree.id,uploader_id=owner.id,filename='second.pdf',title='Synthetic shared durable',category='archive',private=False)
            db.session.add_all([first,second]);db.session.flush();first_id,second_id=first.id,second.id
            db.session.commit()
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path='/search'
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
                page.goto(base+'/search')
                page.get_by_role('searchbox',name='Поиск по сайту').fill('Synthetic shared')
                page.get_by_role('combobox',name='Раздел').select_option('documents')
                page.get_by_role('combobox',name='Область поиска').select_option('all')
                page.get_by_role('button',name='Найти',exact=True).click()
                article=page.locator('article').filter(has=page.get_by_role('heading',name='Synthetic shared document',exact=True))
                expect(article.get_by_role('button',name=re.compile('Переключиться'))).to_be_visible()
                expect(page.get_by_text('Найдено · 2',exact=True)).to_be_visible()
                owner_page.goto(base+f'/tree/documents/{first_id}/edit')
                owner_page.locator('[name=visibility]').select_option('private')
                owner_page.get_by_role('button',name='Сохранить документ',exact=True).click()
                expect(owner_page).to_have_url(base+'/tree/documents')
                with page.expect_response(lambda response:response.request.method=='POST' and response.url==base+'/search/open') as pending:
                    article.get_by_role('button',name=re.compile('Переключиться')).click()
                assert pending.value.status==409
                expect(page.get_by_role('heading',name='Результат недоступен')).to_be_visible()
                assert 'Synthetic shared document' not in page.content()
                expect(page.get_by_text('Текущее дерево не изменилось.',exact=False)).to_be_visible()
                expect(page.get_by_text('Synthetic personal family',exact=True).first).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                page.get_by_role('link',name='Обновить результаты поиска').click()
                expect(page.get_by_role('searchbox',name='Поиск по сайту')).to_have_value('Synthetic shared')
                expect(page.get_by_role('combobox',name='Раздел')).to_have_value('documents')
                expect(page.get_by_role('combobox',name='Область поиска')).to_have_value('all')
                expect(page.get_by_text('Найдено · 1',exact=True)).to_be_visible()
                remaining=page.locator('article').filter(has=page.get_by_role('heading',name='Synthetic shared durable',exact=True))
                remaining.get_by_role('button',name=re.compile('Переключиться')).click()
                expect(page).to_have_url(base+f'/tree/documents#document-{second_id}')
                expect(page.locator(f'#document-{second_id}')).to_be_visible()
                expect(page.locator(f'#document-{first_id}')).to_have_count(0)
                ctx.close();owner_ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: real mobile HTTPS cross-tree search, stale private document rejected without context switch, refreshed search preserves query and scope, valid result opens exact document.')


if __name__=='__main__':
    main()
