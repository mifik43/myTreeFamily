"""Real HTTPS user-facing administrative inspection: restricted viewing, mobile and desktop."""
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
sys.path.insert(0, str(ROOT))
os.environ.update(SECRET_KEY='synthetic-inspection-browser-secret', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, AdminLog, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-inspection-browser-') as tmp:
        temp = Path(tmp)
        cert, key = temp/'cert.pem', temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1',
                        '-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),
                              SECRET_KEY='inspection-browser-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
                              SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=True, SITE_ADMIN_IDS={1,3},
                              SITE_TREE_INSPECTOR_EMAIL='inspection@example.invalid', MAIL_ADMIN_IDS=set(),
                              UPLOAD_FOLDER=str(temp/'uploads'), AUDIO_FOLDER=str(temp/'audio'),
                              DOCUMENT_FOLDER=str(temp/'documents'), MAIL_DEFAULT_SENDER='site@example.test',
                              YANDEX_MAPS_API_KEY=None))
        password = 'synthetic-only-pass'
        with app.app_context():
            for uid, username, email in ((1,'inspection','inspection@example.invalid'),
                                         (2,'owner','owner@example.invalid'),
                                         (3,'other-admin','other-admin@example.invalid')):
                user = User(id=uid, username=username, email=email, is_confirmed=True,
                            password_hash=generate_password_hash(password))
                user.account = Account(verified_email=email)
                db.session.add(user)
            db.session.flush()
            for uid,name in ((1,'Личное дерево'),(2,'Дерево для проверки'),(3,'Дерево второго администратора')):
                db.session.add(Tree(id=uid,user_id=uid,name=name))
            db.session.flush()
            db.session.add_all(TreePermission(user_id=uid,tree_id=uid,role='owner') for uid in (1,2,3))
            db.session.add(Person(id=1,tree_id=1,surname='Свой',name='Персонаж',gender='M'))
            db.session.add(Person(id=2,tree_id=2,surname='Ёлкин',name='Отец',gender='M',birth_year=1940))
            db.session.flush()
            db.session.add(Person(id=3,tree_id=2,surname='Ёлкин',name='Ребёнок',gender='M',father_id=2,
                                  birth_year=1970,extra_info='ExternalPrivateNote'))
            for pid in range(10,40):
                db.session.add(Person(id=pid,tree_id=2,surname='Синтетика',name=f'Персона{pid}',gender='M'))
            db.session.commit()

        server = make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base = f'https://127.0.0.1:{server.server_port}'
        app.config['PUBLIC_BASE_URL'] = base
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                args = dict(headless=True,args=['--no-sandbox'])
                executable=os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE')
                if executable:
                    args['executable_path']=executable
                browser=pw.chromium.launch(**args)

                def login(username,width):
                    context=browser.new_context(ignore_https_errors=True,service_workers='block',
                                                viewport={'width':width,'height':844 if width<500 else 800})
                    context.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page=context.new_page()
                    page.goto(base+'/login')
                    page.locator('[name=username]').fill(username)
                    page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                    return context,page

                for width in (390,1280):
                    context,page=login('inspection',width)
                    page.get_by_role('button',name='Меню профиля · inspection').click()
                    page.get_by_role('link',name='Управление',exact=True).click()
                    page.get_by_role('link',name='Открыть все деревья').click()
                    expect(page.get_by_role('heading',name='Все деревья',exact=True)).to_be_visible()
                    expect(page.get_by_role('heading',name='Дерево для проверки',exact=True)).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.locator('article').filter(has_text='Дерево для проверки').get_by_role('link',name='Посмотреть связи').click()
                    expect(page.get_by_text('Только просмотр',exact=True)).to_be_visible()
                    expect(page.locator('section[aria-label="Родственные связи"] > article')).to_have_count(25)
                    page.get_by_role('button',name='Далее →').click()
                    expect(page.get_by_text('Страница 2 из 2',exact=False)).to_be_visible()
                    expect(page.locator('section[aria-label="Родственные связи"] > article')).to_have_count(7)
                    page.get_by_role('searchbox',name='Поиск персон в дереве').fill('елкин ребенок')
                    page.get_by_role('button',name='Найти').click()
                    expect(page.locator('section[aria-label="Родственные связи"] > article')).to_have_count(1)
                    expect(page.locator('article').get_by_text('Ёлкин Отец',exact=True)).to_be_visible()
                    expect(page.locator('article').get_by_text('Ёлкин Ребёнок',exact=True)).to_be_visible()
                    assert 'ExternalPrivateNote' not in page.content()
                    assert 'q=' not in page.url
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    other=context.new_page()
                    other.goto(base+'/admin/trees/3')
                    expect(other.get_by_role('heading',name='Дерево второго администратора')).to_be_visible()
                    expect(page.get_by_role('heading',name='Дерево для проверки')).to_be_visible()
                    assert context.request.get(base+'/person/3').status==404
                    assert context.request.post(base+'/admin/trees/2',form={'q':'Ёлкин'}).status==400
                    page.goto(base+'/tree')
                    expect(page.get_by_text('Личное дерево',exact=True).first).to_be_visible()
                    context.close()
                for username in ('owner','other-admin'):
                    context,page=login(username,390)
                    assert page.goto(base+'/admin/trees').status==403
                    assert page.goto(base+'/admin/trees/2').status==403
                    context.close()
                browser.close()
            with app.app_context():
                assert set(log.actor_id for log in AdminLog.query.all())=={1}
                assert TreePermission.query.filter_by(user_id=1,tree_id=2).count()==0
                assert db.session.get(Tree,2).user_id==2
        finally:
            server.shutdown()
            thread.join(timeout=5)
    print('PASS: verified admin catalog, relationships, mobile 390px/desktop 1280px, HTTPS CSRF, other admin deny, no active-tree switch.')


if __name__=='__main__':
    main()
