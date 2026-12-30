"""Real HTTPS: an old export dialog cannot download another family's records."""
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-exchange-browser-key',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='exchange-browser-') as tmp:
        temp = Path(tmp)
        cert,key = temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1',
                        '-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],
                        check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),
            SECRET_KEY='exchange-browser-only',WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,
            SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),
            DOCUMENT_FOLDER=str(temp/'documents'),YANDEX_MAPS_API_KEY=None))
        password='synthetic-pass'
        with app.app_context():
            user=User(username='owner',password_hash=generate_password_hash(password),email='test@example.invalid',
                      is_confirmed=True)
            user.account=Account(verified_email=user.email);db.session.add(user);db.session.flush()
            for n in (1,2):
                db.session.add(Tree(id=n,user_id=user.id,name=f'Synthetic Tree {n}'));db.session.flush()
                db.session.add(TreePermission(user_id=user.id,tree_id=n,role='owner'))
                db.session.add(Person(id=n,tree_id=n,surname=f'Fixture{n}',name=f'Person{n}',gender='M'))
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
                for width,height in ((390,844),(1280,800)):
                    ctx=browser.new_context(ignore_https_errors=True,accept_downloads=True,
                                            service_workers='block',viewport={'width':width,'height':height})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    first=ctx.new_page();first.goto(base+'/login')
                    first.locator('[name=username]').fill('owner');first.locator('[name=password]').fill(password)
                    first.locator('#login-form button').click()
                    expect(first).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                    first.wait_for_load_state()
                    first.goto(base+'/tree')
                    expect(first.locator('main h1')).to_have_text('Synthetic Tree 1')
                    first.get_by_role('button',name='Ещё').click()
                    first.get_by_role('button',name='Импорт и экспорт').click()
                    dialog=first.locator('#exchange')
                    expect(dialog.get_by_text('Скачать из дерева «Synthetic Tree 1»')).to_be_visible()
                    old_link=dialog.get_by_role('link',name='Данные для других программ · GEDCOM')
                    second=ctx.new_page();second.goto(base+'/tree')
                    second.get_by_role('combobox',name='Доступные деревья').select_option('2')
                    second.get_by_role('button',name='Переключить').click()
                    expect(second.locator('main h1')).to_have_text('Synthetic Tree 2')
                    downloads=[]
                    first.on('download',lambda item:downloads.append(item.suggested_filename))
                    with first.expect_response(lambda response:'/tree/export/gedcom' in response.url) as reply:
                        old_link.click()
                    assert reply.value.status==409
                    expect(first.locator('main h1')).to_have_text('Дерево изменилось')
                    assert not downloads
                    assert first.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    first.get_by_role('link',name='Открыть текущее дерево').click()
                    expect(first.locator('main h1')).to_have_text('Synthetic Tree 2')
                    first.get_by_role('combobox',name='Доступные деревья').select_option('1')
                    first.get_by_role('button',name='Переключить').click()
                    expect(first.locator('main h1')).to_have_text('Synthetic Tree 1')
                    first.get_by_role('button',name='Ещё').click()
                    first.get_by_role('button',name='Импорт и экспорт').click()
                    with first.expect_download() as downloaded:
                        first.locator('#exchange').get_by_role('link',name='Данные для других программ · GEDCOM').click()
                    item=downloaded.value
                    assert item.suggested_filename=='tree_1.ged'
                    body=item.path().read_text()
                    assert 'Fixture1' in body and 'Fixture2' not in body
                    print(f'PASS: {width}px; stale dialog refused, manual switch and correct GEDCOM recovered.')
                    ctx.close()
                browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)


if __name__=='__main__':
    main()
