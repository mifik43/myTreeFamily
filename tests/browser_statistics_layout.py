"""Statistics remain readable at narrow widths and enlarged browser text."""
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
os.environ.update(SECRET_KEY='synthetic-statistics-layout-testing', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='tree-statistics-layout-') as td:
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
        password = 'statistics-layout-fixture'
        with app.app_context():
            owner = User(username='stats-fixture', email='stats-fixture@example.invalid', is_confirmed=True,
                         password_hash=generate_password_hash(password))
            owner.account = Account(verified_email=owner.email)
            db.session.add(owner); db.session.flush()
            tree = Tree(name='Synthetic statistics', user_id=owner.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'))
            person = Person(tree_id=tree.id, surname='Синтетическая-Двойная-Фамилия', name='Персона', gender='F',
                            birth_year=1890, birth_month=2, birth_day=1, death_year=1994, death_month=4, death_day=1,
                            birth_city='Синтетический город Александровск-Сахалинский')
            db.session.add(person); db.session.flush()
            person_id, full_name = person.id, person.full_name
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
                    page.locator('[name=username]').fill('stats-fixture'); page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    page.goto(base + '/tree/statistics')
                    expect(page.get_by_role('heading', name='Статистика рода')).to_be_visible()
                    # Equivalent to a larger browser default text size, not shrinking the font.
                    for size in (32, 20, 16):
                        page.evaluate('(size) => document.documentElement.style.fontSize = size + "px"', size)
                        if width <= 390 and size == 32:
                            # Ordinary existing label: the previous two-column layout fractured this
                            # single word into four lines. Measure it without relying on new classes.
                            label = page.get_by_text('Персоны', exact=True)
                            assert label.evaluate('''label => {const r=document.createRange();r.selectNodeContents(label);
                              return r.getClientRects().length === 1;}'''), (width, size)
                        metrics = page.locator('.family-stat-metric')
                        expect(metrics).to_have_count(4)
                        for label, value in [('Персоны', '1'), ('Поколения', '1'), ('Браки', '0'), ('Известен год рождения', '1')]:
                            metric = metrics.filter(has=page.get_by_text(label, exact=True))
                            expect(metric.locator('strong')).to_have_text(value)
                            assert abs(metric.locator('span').evaluate('el => parseFloat(getComputedStyle(el).fontSize)') - size) < .1
                        grid = page.locator('.family-stat-grid').evaluate('''grid => {
                          const g=grid.getBoundingClientRect();return {width:g.width,left:g.left,right:g.right,cards:[...grid.children].map(c=>{
                            const b=c.getBoundingClientRect(),v=c.querySelector('strong').getBoundingClientRect();
                            return {left:b.left,right:b.right,top:b.top,bottom:b.bottom,valueBottom:v.bottom};})};}''')
                        cols = 4 if grid['width'] >= 37 * size - .1 else 2 if grid['width'] >= 18 * size - .1 else 1
                        assert len({round(c['left']) for c in grid['cards']}) == cols, (width, size, grid)
                        for c in grid['cards']:
                            assert c['left'] >= grid['left'] - 1 and c['right'] <= grid['right'] + 1 and c['right'] <= width + 1, (width, size, c)
                        # Complete rows align numbers along the bottom, even with multi-line headings.
                        for index in range(0, 4, cols):
                            row = grid['cards'][index:index+cols]
                            assert max(c['valueBottom'] for c in row) - min(c['valueBottom'] for c in row) < 1, (width, size, row)
                        rows = page.locator('.family-stat-row')
                        expect(rows).to_have_count(5)
                        for row in rows.all():
                            dims = row.evaluate('''row => {
                              const rect = el => {const r=el.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width};};
                              const lines = el => {const range=document.createRange();range.selectNodeContents(el);return [...range.getClientRects()].map(r=>({left:r.left,right:r.right}));};
                              const label=row.firstElementChild, number=row.querySelector('strong');
                              return {row:rect(row),card:rect(row.closest('.card')),label:rect(label),number:rect(number),labelLines:lines(label),numberLines:lines(number)};
                            }''')
                            assert len(dims['numberLines']) == 1, (width, size, dims)
                            for box in dims['labelLines'] + dims['numberLines']:
                                assert box['left'] >= dims['row']['left'] - 1 and box['right'] <= dims['row']['right'] + 1, (width, size, dims)
                            assert dims['row']['right'] <= dims['card']['right'] and dims['card']['right'] <= width + 1, (width, size, dims)
                            if dims['row']['width'] < 10 * size - 1:
                                assert abs(dims['label']['width'] - dims['row']['width']) < 1 and dims['number']['top'] >= dims['label']['bottom'], (width, size, dims)
                        expect(page.locator('.family-stat-lifespan .family-stat-row strong')).to_have_text('104')
                        print(f'{width}px / {size}px font: {cols} readable metric column(s); chart/age labels and counts inside cards')
                    # The normal long-lived-person link retains the full name and ordinary profile destination.
                    link = page.locator('.family-stat-lifespan').get_by_role('link', name=re.compile(re.escape(full_name)))
                    expect(link).to_have_attribute('href', f'/person/{person_id}')
                    link.focus(); expect(link).to_be_focused(); page.keyboard.press('Enter')
                    expect(page).to_have_url(base + f'/person/{person_id}')
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: statistics cards/values fit at 320/390/1280px and 100/125/200% font; unchanged metrics and profile navigation.')


if __name__ == '__main__':
    main()
