"""Real HTTPS graphical hierarchy regression, only synthetic local data."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server, WSGIRequestHandler
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(SECRET_KEY='synthetic-graph-browser-secret', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, GraphPosition, Marriage, Person, SiblingLink, Tree, TreePermission, User, db


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


def main():
    with tempfile.TemporaryDirectory(prefix='family-graph-browser-') as tmp:
        temp = Path(tmp)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes',
                        '-days', '1', '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),
                              SECRET_KEY='graph-browser-only-not-production', WTF_CSRF_ENABLED=True,
                              WTF_CSRF_SSL_STRICT=True, SESSION_COOKIE_SECURE=True,
                              MAIL_SUPPRESS_SEND=True, MAIL_ADMIN_IDS=set(), SITE_ADMIN_IDS=set(),
                              UPLOAD_FOLDER=str(temp/'uploads'), AUDIO_FOLDER=str(temp/'audio'),
                              DOCUMENT_FOLDER=str(temp/'docs'), YANDEX_MAPS_API_KEY=None))
        password = 'synthetic-graph-password'
        with app.app_context():
            user = User(username='graph-fixture', password_hash=generate_password_hash(password),
                        is_confirmed=True, email='graph-fixture@example.test')
            user.account = Account(verified_email=user.email)
            db.session.add(user); db.session.flush()
            tree = Tree(name='Synthetic family', user_id=user.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=user.id, tree_id=tree.id, role='owner'))

            def person(name, year, gender='M', **kwargs):
                p = Person(tree_id=tree.id, surname='Fixture', name=name, gender=gender, birth_year=year, **kwargs)
                db.session.add(p); db.session.flush(); return p

            father = person('Father', 1940); mother = person('Mother', 1942, 'F')
            db.session.add(Marriage(husband_id=father.id, wife_id=mother.id))
            child = person('Child', 1968, father_id=father.id, mother_id=mother.id)
            sibling = person('Sibling', 1972, 'F', father_id=father.id, mother_id=mother.id)
            spouse = person('Spouse', 1970, 'F')
            db.session.add(Marriage(husband_id=child.id, wife_id=spouse.id))
            grandchild = person('Grandchild', 1998, father_id=child.id, mother_id=spouse.id)
            independent = person('Independent', None)
            db.session.add(SiblingLink(tree_id=tree.id, person1_id=independent.id,
                                      person2_id=grandchild.id, relation_type='godparent'))
            db.session.add(GraphPosition(user_id=user.id, tree_id=tree.id, person_id=father.id, x=1234, y=543))
            db.session.commit()
            ids = {p.name:p.id for p in (father, mother, child, sibling, spouse, grandchild, independent)}
        server = make_server('127.0.0.1', 0, app, threaded=True, ssl_context=(str(cert), str(key)),
                             request_handler=QuietHandler)
        base = f'https://127.0.0.1:{server.server_port}'; app.config['PUBLIC_BASE_URL'] = base
        thread = Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            with sync_playwright() as p:
                kwargs = {'headless':True, 'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    kwargs['executable_path'] = os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser = p.chromium.launch(**kwargs); errors = []

                def open_page(width):
                    ctx = browser.new_context(ignore_https_errors=True, service_workers='block',
                                              accept_downloads=True, viewport={'width':width, 'height':900})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page = ctx.new_page(); page.on('pageerror', lambda e:errors.append(str(e)))
                    page.goto(base+'/login')
                    page.locator('input[name=username]').fill('graph-fixture')
                    page.locator('input[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                    page.goto(base+'/tree?view=tree')
                    expect(page.locator('#mynetwork canvas')).to_be_visible()
                    page.wait_for_function('typeof network !== "undefined"')
                    return page

                page = open_page(1360)
                picked = lambda page, name: page.evaluate('(id) => network.getPositions([id])[id]', ids[name])
                expected = lambda page, name: page.evaluate('(id) => graph.hierarchy[id]', ids[name])
                def same_point(point, layout):
                    return point == {'x':layout['x'], 'y':layout['y']}
                for name in ids:
                    assert same_point(picked(page, name), expected(page, name)), name
                assert picked(page, 'Father')['y'] == picked(page, 'Mother')['y']
                assert picked(page, 'Father')['y'] < picked(page, 'Child')['y'] < picked(page, 'Grandchild')['y']
                assert picked(page, 'Child')['y'] == picked(page, 'Spouse')['y']
                expect(page.locator('#layout-actions')).to_be_hidden()
                assert page.evaluate('network.physics.options.enabled') is False
                assert page.evaluate('edges.get().filter(e => !e.hidden).every(e => ["parents","marriages"].includes(e.kind))')
                assert page.evaluate('edges.get().some(e => e.sharedConnector && !e.hidden)')
                page.locator('#connections').select_option('siblings')
                assert page.evaluate('edges.get().filter(e => !e.hidden).every(e => e.kind === "siblings")')
                page.locator('#connections').select_option('family')
                page.locator('#graph-layout').select_option('manual')
                expect(page.locator('#layout-actions')).to_be_visible()
                assert picked(page, 'Father') == {'x':1234, 'y':543}
                assert page.evaluate('edges.get().every(e => !e.sharedConnector)')
                page.locator('#graph-layout').select_option('hierarchy')
                assert same_point(picked(page, 'Father'), expected(page, 'Father'))
                expect(page.locator('#layout-actions')).to_be_hidden()
                page.reload()
                assert same_point(picked(page, 'Father'), expected(page, 'Father'))
                page.locator('#graph-layout').select_option('manual')
                assert picked(page, 'Father') == {'x':1234, 'y':543}  # Old pins preserved.
                page.locator('#graph-layout').select_option('hierarchy')
                if os.getenv('FAMILY_GRAPH_SCREENSHOT'):
                    page.locator('#graph-panel').screenshot(path=os.environ['FAMILY_GRAPH_SCREENSHOT'])
                # Export and navigation remain available.
                with page.expect_download() as downloaded:
                    page.locator('#download-graph').click()
                assert downloaded.value.suggested_filename.endswith('.png')
                assert Path(downloaded.value.path()).read_bytes()[:8] == b'\x89PNG\r\n\x1a\n'
                page.locator('#graph-person').select_option(str(ids['Grandchild']))
                expect(page.locator('#open-person')).to_have_attribute('href', f'/person/{ids["Grandchild"]}')
                page.locator('#open-person').click()
                expect(page).to_have_url(f'{base}/person/{ids["Grandchild"]}')
                page.goto(f'{base}/tree?view=tree&branch=ancestors&focus={ids["Grandchild"]}')
                assert picked(page, 'Father')['y'] < picked(page, 'Child')['y'] < picked(page, 'Grandchild')['y']
                page.goto(base+'/tree?view=tree&search=Grandchild')
                assert page.evaluate('nodes.getIds().length') == 1
                assert page.evaluate('edges.get().length') == 0
                mobile = open_page(390)
                mobile.locator('#graph-person').select_option(str(ids['Child']))
                expect(mobile.locator('#open-person')).to_be_visible()
                assert mobile.evaluate('document.querySelector("#graph-panel").getBoundingClientRect().width <= innerWidth+1')
                # A legacy parent cycle is visible as a warning, not discarded.
                with app.app_context():
                    db.session.get(Person, ids['Father']).father_id = ids['Child']
                    db.session.commit()
                page.goto(base+'/tree?view=tree')
                expect(page.locator('#graph-panel')).to_contain_text('Найдено противоречивых связей родителей')
                assert page.evaluate('nodes.getIds().length') == len(ids)
                assert page.evaluate('edges.get().some(e => e.layout_conflict && !e.hidden)')
                assert not errors, errors
                browser.close()
                print('PASS: automatic graph hierarchy, spouse levels, fixed positions, manual pins preserved, filters, PNG, profile and mobile.')
        finally:
            server.shutdown(); thread.join(timeout=3)


if __name__ == '__main__':
    main()
