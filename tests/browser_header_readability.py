"""Header brand and ordinary account controls fit enlarged browser text."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(SECRET_KEY='synthetic-header-layout-testing', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='tree-header-layout-') as td:
        temp = Path(td)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///' + str(temp / 'test.db'),
                              SECRET_KEY='layout-test-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
                              SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=True, MAIL_ADMIN_IDS=set(),
                              SITE_ADMIN_IDS=set(), UPLOAD_FOLDER=str(temp / 'uploads'),
                              AUDIO_FOLDER=str(temp / 'audio'), DOCUMENT_FOLDER=str(temp / 'documents'),
                              MAIL_DEFAULT_SENDER='site@example.test', YANDEX_MAPS_API_KEY=None))
        password = 'header-layout-fixture'
        with app.app_context():
            owner = User(username='header-fixture', email='header-fixture@example.invalid', is_confirmed=True,
                         password_hash=generate_password_hash(password))
            owner.account = Account(verified_email=owner.email)
            db.session.add(owner); db.session.flush()
            tree = Tree(name='Synthetic statistics', user_id=owner.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'))
            db.session.commit()
        server = make_server('127.0.0.1', 0, app, threaded=True, ssl_context=(str(cert), str(key)))
        base = f'https://127.0.0.1:{server.server_port}'
        app.config['PUBLIC_BASE_URL'] = base
        thread = Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            with sync_playwright() as pw:
                args = {'headless': True, 'args': ['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path'] = os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser = pw.chromium.launch(**args)
                for width in (320, 390, 1280):
                    ctx = browser.new_context(ignore_https_errors=True, service_workers='block',
                                              viewport={'width': width, 'height': 844})
                    ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                    page = ctx.new_page(); page.goto(base + '/login')
                    page.locator('[name=username]').fill('header-fixture'); page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    page.goto(base + '/tree/statistics')
                    expect(page.get_by_role('heading', name='Статистика рода')).to_be_visible()
                    nav = page.get_by_role('navigation', name='Основная навигация')
                    brand = nav.get_by_role('link', name='Семейное древо · Главная')
                    account = nav.get_by_role('button', name='Меню профиля · header-fixture')
                    notices = nav.get_by_role('link', name=re.compile('^Уведомления'))
                    for size in (32, 20, 16):
                        page.evaluate('(size) => document.documentElement.style.fontSize = size + "px"', size)
                        dims = nav.evaluate("""nav=>{
                          const rect=el=>{const r=el.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};};
                          const brand=nav.querySelector('.navbar-brand'),span=brand.querySelector('span'),controls=nav.querySelector('.navbar > .container > .ms-auto');
                          const range=document.createRange();range.selectNodeContents(span);
                          return {nav:rect(nav),row:rect(brand.parentElement),brand:rect(brand),title:[...range.getClientRects()].map(r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom})),controls:rect(controls),buttons:[...controls.querySelectorAll(':scope > a,:scope > .dropdown > button')].map(rect)};
                        }""")
                        # Baseline fails at 320px/200%: account ends outside the screen.
                        for box in [dims['brand'], dims['controls'], *dims['buttons'], *dims['title']]:
                            assert box['left'] >= -1 and box['right'] <= width + 1, (width, size, dims)
                            assert box['top'] >= dims['nav']['top']-.1 and box['bottom'] <= dims['nav']['bottom']+.1, (width, size, dims)
                        for box in dims['title']:
                            assert box['left'] >= dims['brand']['left']-.1 and box['right'] <= dims['brand']['right']+.1, (width, size, dims)
                        b, c = dims['brand'], dims['controls']
                        assert b['right'] <= c['left'] + .1 or b['bottom'] <= c['top'] + .1, (width, size, dims)
                        assert all(box['height'] >= 44 for box in dims['buttons']), dims
                        expect(brand).to_have_text('Семейное древо')
                        expect(account).to_be_visible()
                        expect(notices).to_be_visible()
                        assert brand.evaluate("el => parseFloat(getComputedStyle(el).fontSize)") >= size * 1.05 - .1
                        if size == 32:
                            # Actual normal profile menu is opened; accessibility name/label
                            # remain unchanged. No permission or protected workflow involved.
                            account.click()
                            expect(nav.get_by_text('Цветовая тема', exact=True)).to_be_visible()
                            account.click()
                        print(f"{width}px / {size}px font: brand right {b['right']:.1f}, controls right {c['right']:.1f}, title lines {len(dims['title'])}, header height {dims['nav']['height']:.1f}")
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: ordinary header controls remain visible and usable at 320/390/1280px and enlarged text.')


if __name__ == '__main__':
    main()
