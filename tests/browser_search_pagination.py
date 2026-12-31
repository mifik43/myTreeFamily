"""Real HTTPS site-search pagination and accessible controls; synthetic database only."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(SECRET_KEY='synthetic-search-pagination', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='tree-search-pages-') as td:
        temp = Path(td)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///' + str(temp / 'test.db'),
                              SECRET_KEY='pagination-test-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
                              SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=True, MAIL_ADMIN_IDS=set(),
                              SITE_ADMIN_IDS=set(), UPLOAD_FOLDER=str(temp / 'uploads'),
                              AUDIO_FOLDER=str(temp / 'audio'), DOCUMENT_FOLDER=str(temp / 'documents'),
                              MAIL_DEFAULT_SENDER='site@example.test', YANDEX_MAPS_API_KEY=None))
        password = 'search-pagination-fixture'
        with app.app_context():
            owner = User(username='pagination-fixture', email='pagination-fixture@example.invalid',
                         is_confirmed=True, password_hash=generate_password_hash(password))
            owner.account = Account(verified_email=owner.email)
            outsider = User(username='pagination-outsider', email='outsider@example.invalid',
                            is_confirmed=True, password_hash=generate_password_hash(password))
            db.session.add_all([owner, outsider]); db.session.flush()
            own = Tree(name='Synthetic current', user_id=owner.id)
            second = Tree(name='Synthetic second', user_id=owner.id)
            foreign = Tree(name='Unrelated', user_id=outsider.id)
            db.session.add_all([own, second, foreign]); db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id, tree_id=t.id, role='owner')
                                for t in (own, second)])
            for tree, count in [(own, 25), (second, 17), (foreign, 1)]:
                db.session.add_all(Person(tree_id=tree.id, surname='Найденные', name=f'Персона{i:02}',
                                          gender='M') for i in range(count))
            db.session.commit()
        server = make_server('127.0.0.1', 0, app, threaded=True, ssl_context=(str(cert), str(key)))
        base = f'https://127.0.0.1:{server.server_port}'
        app.config['PUBLIC_BASE_URL'] = base
        thread = Thread(target=server.serve_forever, daemon=True); thread.start()
        filters = dict(q='Найденные', section='people', scope='all')
        query = base + '/search?' + urlencode(filters)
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
                    page = ctx.new_page(); errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(base + '/login')
                    page.locator('[name=username]').fill('pagination-fixture')
                    page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base) + r'/login(?:\?.*)?$'))
                    page.goto(query)
                    top = page.get_by_role('navigation', name='Страницы результатов поиска · начало')
                    bottom = page.get_by_role('navigation', name='Страницы результатов поиска · конец')
                    expect(page.get_by_role('heading', name='Найдено · 42')).to_be_visible()
                    expect(page.get_by_text('Показано 1–20 из 42')).to_be_visible()
                    expect(page.locator('article')).to_have_count(20)
                    expect(top.get_by_text('Страница 1 из 3')).to_be_visible()
                    expect(top.get_by_role('link', name='← Назад')).to_have_count(0)
                    top.get_by_role('link', name='Далее →').click()
                    expect(page.get_by_text('Показано 21–40 из 42')).to_be_visible()
                    expect(page.locator('article')).to_have_count(20)
                    for key, value in dict(filters, page='2').items():
                        assert parse_qs(urlsplit(page.url).query)[key] == [value]
                    for size in (32, 16):
                        page.evaluate('(size) => document.documentElement.style.fontSize = size + "px"', size)
                        for nav in (top, bottom):
                            expect(nav.get_by_text('Страница 2 из 3')).to_be_visible()
                            for link in nav.get_by_role('link').all():
                                box = link.bounding_box()
                                assert box and box['x'] >= -1 and box['x'] + box['width'] <= width + 1, (width, size, box)
                                assert box['height'] >= 44 and box['width'] >= 44, (width, size, box)
                        print(f'{width}px / {size}px root font: both pagers remain within viewport and controls are >=44px')
                    bottom.get_by_role('link', name='Далее →').click()
                    expect(page.get_by_text('Показано 41–42 из 42')).to_be_visible()
                    expect(page.locator('article')).to_have_count(2)
                    expect(top.get_by_role('link', name='Далее →')).to_have_count(0)
                    bottom.get_by_role('link', name='← Назад').click()
                    expect(top.get_by_text('Страница 2 из 3')).to_be_visible()
                    page.goto(query + '&page=999')
                    expect(page.get_by_text('Показано 41–42 из 42')).to_be_visible()
                    assert parse_qs(urlsplit(page.url).query) == {k: [v] for k, v in dict(filters, page='3').items()}
                    expect(page.get_by_role('searchbox', name='Поиск по сайту')).to_have_value('Найденные')
                    expect(page.get_by_role('combobox', name='Раздел')).to_have_value('people')
                    expect(page.get_by_role('combobox', name='Область поиска')).to_have_value('all')
                    page.get_by_role('searchbox', name='Поиск по сайту').fill('Ничего не найдено')
                    page.get_by_role('button', name='Найти', exact=True).click()
                    expect(page.get_by_role('heading', name='Найдено · 0')).to_be_visible()
                    expect(top).to_have_count(0); expect(bottom).to_have_count(0)
                    assert not errors, errors
                    ctx.close()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=3)
    print('PASS: actual search navigation at 320/390/1280px, enlarged text, retained filters, stale page recovery, zero-result state.')


if __name__ == '__main__':
    main()
