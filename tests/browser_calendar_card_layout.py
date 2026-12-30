"""Ordinary long-name calendar cards keep both names readable on a phone."""
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(SECRET_KEY='synthetic-calendar-layout-testing', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Marriage, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='tree-calendar-card-layout-') as td:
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
        password = 'calendar-layout-fixture'
        with app.app_context():
            owner = User(username='calendar-fixture', email='calendar-fixture@example.invalid', is_confirmed=True,
                         password_hash=generate_password_hash(password))
            owner.account = Account(verified_email=owner.email)
            db.session.add(owner); db.session.flush()
            tree = Tree(name='Synthetic calendar', user_id=owner.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'))
            husband = Person(tree_id=tree.id, surname='Синтетический-Римский-Корсаков', name='Александр',
                             patronymic='Александрович', gender='M', birth_year=1980, birth_month=2, birth_day=28)
            wife = Person(tree_id=tree.id, surname='Синтетическая-Римская-Корсакова', name='Александра',
                          patronymic='Александровна', gender='F', birth_year=1980, birth_month=2, birth_day=28)
            db.session.add_all([husband, wife]); db.session.flush()
            db.session.add(Marriage(husband_id=husband.id, wife_id=wife.id, marriage_date=date(2000, 2, 28)))
            ids = {person.full_name: person.id for person in (husband, wife)}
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
                    page.locator('[name=username]').fill('calendar-fixture'); page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    page.goto(base + '/tree/calendar')
                    page.get_by_role('spinbutton', name='Год').fill('2026')
                    page.get_by_role('combobox', name='Месяц').select_option('2')
                    page.get_by_role('button', name='Показать', exact=True).click()
                    expect(page.get_by_role('combobox', name='Месяц')).to_have_value('2')
                    expect(page.locator('article')).to_have_count(3)
                    marriage = page.locator('article').filter(has_text='Годовщина свадьбы')
                    expect(marriage).to_have_count(1)
                    expect(marriage.locator('.event-date')).to_have_text('28.02')
                    expect(marriage.get_by_text('Годовщина свадьбы · 28.02.2000', exact=True)).to_be_visible()
                    expect(marriage.get_by_text('26 лет', exact=False)).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                    if width <= 575:
                        # Measure the ordinary existing links, regardless of wrapper names.
                        # On the former layout the first name started in a narrow second column.
                        for card in page.locator('article').all():
                            assert card.evaluate('''card => Math.abs(card.querySelector('a').getBoundingClientRect().left -
                                card.querySelector('.event-date').getBoundingClientRect().left) < 2'''), width
                    expect(page.locator('.calendar-event-row')).to_have_count(3)
                    for row in page.locator('.calendar-event-row').all():
                        dims = row.evaluate('''row => {
                            const rect = el => {const r = el.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width};};
                            const d=row.querySelector('.event-date');const range=document.createRange();range.selectNodeContents(d);
                            return {row:rect(row),date:rect(d),kind:rect(row.querySelector('.calendar-event-kind')),
                              people:rect(row.querySelector('.calendar-event-people')),dateLines:range.getClientRects().length};
                        }''')
                        assert dims['dateLines'] == 1, (width, dims)
                        if width <= 575:
                            # Full card width below the date/type row, not a narrow strip next to it.
                            assert abs(dims['people']['width'] - dims['row']['width']) < 2, (width, dims)
                            assert dims['people']['top'] >= max(dims['date']['bottom'], dims['kind']['bottom']), (width, dims)
                            assert abs(dims['people']['left'] - dims['date']['left']) < 2, (width, dims)
                        else:
                            assert dims['date']['right'] < dims['people']['left'], (width, dims)
                            assert abs(dims['kind']['left'] - dims['people']['left']) < 2, (width, dims)
                    # No truncation of either person; the same ordinary profile destinations still work.
                    for name, person_id in ids.items():
                        link = marriage.get_by_role('link', name=name, exact=True)
                        expect(link).to_be_visible(); expect(link).to_have_attribute('href', f'/person/{person_id}')
                    link = marriage.get_by_role('link', name=next(iter(ids)), exact=True)
                    link.focus(); expect(link).to_be_focused(); page.keyboard.press('Enter')
                    expect(page).to_have_url(base + f'/person/{next(iter(ids.values()))}')
                    print(f'{width}px: three complete calendar cards; date, both names and profile link fit.')
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: calendar card layout mobile and desktop, date filter and ordinary profile navigation.')


if __name__ == '__main__':
    main()
