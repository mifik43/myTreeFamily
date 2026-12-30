"""Real browser layout check for an ordinary, synthetic 24-generation list."""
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
os.environ.update(SECRET_KEY='synthetic-deep-list', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='tree-list-layout-') as tmp:
        temp = Path(tmp)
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
        password = 'layout-fixture-password'
        with app.app_context():
            user = User(username='list-fixture', email='list-fixture@example.invalid', is_confirmed=True,
                        password_hash=generate_password_hash(password))
            user.account = Account(verified_email=user.email)
            db.session.add(user); db.session.flush()
            tree = Tree(name='Synthetic twenty-four generations', user_id=user.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=user.id, tree_id=tree.id, role='owner'))
            parent = None
            for depth in range(24):
                person = Person(tree_id=tree.id, surname='СинтетическаяФамилия', name=f'Поколение{depth + 1}',
                                gender='M', birth_year=1400 + depth * 25, father_id=parent)
                db.session.add(person); db.session.flush()
                parent = person.id
            target_id = parent
            db.session.commit()
        server = make_server('127.0.0.1', 0, app, threaded=True, ssl_context=(str(cert), str(key)))
        base = f'https://127.0.0.1:{server.server_port}'
        app.config['PUBLIC_BASE_URL'] = base
        thread = Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            with sync_playwright() as pw:
                opts = {'headless': True, 'args': ['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    opts['executable_path'] = os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser = pw.chromium.launch(**opts)
                for width in (320, 390, 1280):
                    ctx = browser.new_context(ignore_https_errors=True, service_workers='block',
                                              viewport={'width': width, 'height': 844})
                    ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                    page = ctx.new_page(); page.goto(base + '/login')
                    page.locator('[name=username]').fill('list-fixture'); page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    page.goto(base + '/tree?view=list')
                    expect(page.locator('.branch')).to_have_count(24)
                    target = page.locator(f'.branch a[href="/person/{target_id}"]')
                    expect(target).to_have_count(1)
                    dims = target.evaluate('el => ({left:el.getBoundingClientRect().left,right:el.getBoundingClientRect().right,width:el.getBoundingClientRect().width,pageWidth:innerWidth,scrollWidth:document.documentElement.scrollWidth})')
                    assert dims['left'] >= 0 and dims['right'] <= width + 1 and dims['width'] >= 120 and dims['scrollWidth'] <= width + 1, (width, dims)
                    expect(target.locator('..').get_by_text('Поколение 24', exact=True)).to_be_visible()
                    expect(page.locator('.family-list-root .branch[data-generation="24"]')).to_have_count(1)
                    print(f'{width}px: deepest link x={dims["left"]:.0f}–{dims["right"]:.0f}, page width={dims["scrollWidth"]}')
                    page.locator('.branch[data-generation="23"] > .family-list-entry a').focus()
                    page.keyboard.press('Tab'); expect(target).to_be_focused()
                    if width == 1280:
                        page.keyboard.press('Enter')
                    else:
                        target.click()
                    expect(page).to_have_url(base + f'/person/{target_id}')
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: 24-generation list fits 320/390/1280px; generation label, readable names, keyboard and link navigation.')


if __name__ == '__main__':
    main()
