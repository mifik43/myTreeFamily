"""A normal hierarchy card keeps its visible text inside its fixed bounds."""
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
os.environ.update(SECRET_KEY='synthetic-card-readability-testing', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='tree-card-readability-') as td:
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
        password = 'card-readability-fixture'
        with app.app_context():
            owner = User(username='card-fixture', email='card-fixture@example.invalid', is_confirmed=True,
                         password_hash=generate_password_hash(password))
            owner.account = Account(verified_email=owner.email)
            db.session.add(owner); db.session.flush()
            tree = Tree(name='Synthetic hierarchy', user_id=owner.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'))
            person = Person(tree_id=tree.id, surname='Синтетический-Римский-Корсаков', name='Александр',
                            patronymic='Александрович', gender='M', birth_year=1890, death_year=1994,
                            birth_notes='предположительно зимой 1890 года',
                            death_notes='по семейным записям весной 1994 года')
            db.session.add(person); db.session.flush()
            person_id, full_name = person.id, person.full_name
            dates = person.birth_display + ' – ' + person.death_display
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
                    page.locator('[name=username]').fill('card-fixture'); page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    page.goto(base + '/tree?view=tree_view')
                    card = page.locator('.family-person-card')
                    expect(card).to_have_count(1)
                    expect(card).to_have_attribute('href', f'/person/{person_id}')
                    expect(card.locator('strong')).to_have_text(full_name)
                    expect(card.locator('strong')).to_have_attribute('title', full_name)
                    expect(card.locator('.family-person-dates')).to_have_text(dates)
                    # Equivalent to a larger browser default text size, not zooming the diagram.
                    for size in (20, 32, 16):
                        page.evaluate('(size) => document.documentElement.style.fontSize = size + "px"', size)
                        dims = card.evaluate('''card => {
                            const rect = el => {const r = el.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};};
                            const name=card.querySelector('strong'), dates=card.querySelector('.family-person-dates');
                            return {card:rect(card),text:rect(card.querySelector('.family-person-text')),name:rect(name),dates:rect(dates),
                              nameSize:parseFloat(getComputedStyle(name).fontSize),dateSize:parseFloat(getComputedStyle(dates).fontSize),
                              action:rect(card.querySelector('.family-person-action')),avatar:rect(card.querySelector('.family-person-initial'))};
                        }''')
                        assert abs(dims['card']['width'] - 270) < 1 and abs(dims['card']['height'] - 126) < 1, (width, size, dims)
                        assert abs(dims['nameSize'] - .94 * size) < .1 and abs(dims['dateSize'] - .78 * size) < .1, (width, size, dims)
                        visible = ['name', 'dates', 'text'] + (['action', 'avatar'] if size == 16 else [])
                        for part in visible:
                            box = dims[part]
                            assert box['height'] > 0 and box['width'] > 0, (width, size, part, dims)
                            assert box['top'] >= dims['card']['top'] + 2 and box['bottom'] <= dims['card']['bottom'] - 2, (width, size, part, dims)
                            assert box['left'] >= dims['card']['left'] and box['right'] <= dims['card']['right'], (width, size, part, dims)
                        if size != 16:
                            assert dims['action']['height'] == 0 and dims['avatar']['height'] == 0, (width, size, dims)
                        print(f'{width}px / {size}px font: text height {dims["text"]["height"]:.1f}px within fixed 126px card')
                    # The complete card remains keyboard-operable and opens the same normal profile.
                    page.evaluate('document.documentElement.style.fontSize = "20px"')
                    card.focus(); expect(card).to_be_focused(); page.keyboard.press('Enter')
                    expect(page).to_have_url(base + f'/person/{person_id}')
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: hierarchy card text contained at 100/125/200% font and 320/390/1280px; card dimensions and profile navigation unchanged.')


if __name__ == '__main__':
    main()
