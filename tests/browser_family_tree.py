"""Real mobile/desktop hierarchy browser regression on synthetic local data."""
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
os.environ.update(SECRET_KEY='synthetic-tree-browser-secret', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Marriage, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='family-hierarchy-browser-') as tmp:
        temp = Path(tmp)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(
            ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes',
             '-days', '1', '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        app = create_app(dict(
            TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),
            SECRET_KEY='hierarchy-browser-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
            SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=True, MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(), UPLOAD_FOLDER=str(temp/'uploads'), AUDIO_FOLDER=str(temp/'audio'),
            DOCUMENT_FOLDER=str(temp/'documents'), MAIL_DEFAULT_SENDER='site@example.test',
            YANDEX_MAPS_API_KEY=None,
        ))
        password = 'synthetic-hierarchy-password'
        with app.app_context():
            user = User(username='tree-fixture', password_hash=generate_password_hash(password),
                        is_confirmed=True, email='tree-fixture@example.test')
            user.account = Account(verified_email=user.email)
            db.session.add(user); db.session.flush()
            tree = Tree(name='Synthetic family', user_id=user.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=user.id, tree_id=tree.id, role='owner'))
            def person(name, year, gender='M', **kwargs):
                p=Person(tree_id=tree.id,surname='Fixture',name=name,gender=gender,birth_year=year,**kwargs)
                db.session.add(p);db.session.flush();return p
            father=person('Father',1940)
            mother=person('Mother',1943,'F')
            db.session.add(Marriage(husband_id=father.id,wife_id=mother.id))
            child=person('Child',1970,father_id=father.id,mother_id=mother.id)
            spouse=person('Spouse',1972,'F')
            db.session.add(Marriage(husband_id=child.id,wife_id=spouse.id))
            grandchild=person('Grandchild',2000,father_id=child.id,mother_id=spouse.id)
            other=person('Independent',1950)
            db.session.commit()
            ids={p.name:p.id for p in (father,mother,child,spouse,grandchild,other)}
            tree_id=tree.id
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with sync_playwright() as p:
                kwargs={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    kwargs['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=p.chromium.launch(**kwargs);errors=[]
                def page(width):
                    ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':width,'height':844})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    pg=ctx.new_page();pg.on('pageerror',lambda e:errors.append(str(e)))
                    pg.goto(base+'/login');pg.locator('input[name=username]').fill('tree-fixture');pg.locator('input[name=password]').fill(password)
                    pg.locator('#login-form button').click();expect(pg).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                    pg.goto(base+'/tree?view=tree_view');return pg
                desktop=page(1280)
                tree_view=desktop.locator('#familyHierarchy')
                expect(tree_view).to_be_visible()
                expect(tree_view.locator('.family-person-card')).to_have_count(6)
                expect(tree_view.locator('.family-branch')).to_have_count(2)
                cards=desktop.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.family-person-card')].map(e=>[e.dataset.personId,{x:Number(e.dataset.x),y:Number(e.dataset.y),g:Number(e.dataset.generation),href:e.getAttribute('href')}]))""")
                assert len(cards)==6
                def position(name):return cards[str(ids[name])]
                assert position('Father')['y']==position('Mother')['y']
                assert position('Child')['y']==position('Spouse')['y']
                assert position('Father')['y']<position('Child')['y']<position('Grandchild')['y']
                assert abs(position('Father')['x']-position('Mother')['x'])>=330
                assert len({c['href'] for c in cards.values()})==6
                expect(tree_view.locator('.family-link-parent').first).to_be_visible()
                expect(tree_view.locator('.family-link-spouse')).to_have_count(2)
                if os.getenv('FAMILY_TREE_SCREENSHOT_DIR'):
                    screenshots=Path(os.environ['FAMILY_TREE_SCREENSHOT_DIR']);screenshots.mkdir(parents=True,exist_ok=True)
                    tree_view.screenshot(path=str(screenshots/'family-tree-desktop.png'))
                # Select and focus a profile without navigating away first.
                desktop.locator('#familyFind').select_option(str(ids['Grandchild']))
                desktop.locator('#familyFindButton').click()
                target=desktop.locator(f'#familyPerson-{ids["Grandchild"]}')
                expect(target).to_have_class(re.compile('family-highlight'))
                expect(target).to_be_focused()
                desktop.locator('#familyZoomOut').click()
                expect(desktop.locator('#familyZoomValue')).to_have_text('85%')
                target.click();expect(desktop).to_have_url(base+position('Grandchild')['href'])
                # Filtered tree must not render hidden relatives or SVG edges to them.
                desktop.goto(base+'/tree?view=tree_view&search=Grandchild')
                expect(desktop.locator('.family-person-card')).to_have_count(1)
                expect(desktop.locator('.family-link-parent')).to_have_count(0)
                expect(desktop.locator('.family-link-spouse')).to_have_count(0)
                mobile=page(390)
                expect(mobile.locator('.family-person-card')).to_have_count(6)
                dimensions=mobile.evaluate("""() => {const root=document.querySelector('#familyHierarchy'),v=document.querySelector('.family-viewport');return {width:root.getBoundingClientRect().width,viewport:innerWidth,scroll:v.scrollWidth,client:v.clientWidth};}""")
                assert dimensions['width']<=dimensions['viewport']+1 and dimensions['scroll']>dimensions['client'],dimensions
                mobile.locator('#familyFit').click()
                expect(mobile.locator('#familyZoomValue')).not_to_have_text('100%')
                mobile.locator('#familyFind').select_option(str(ids['Mother']))
                mobile.locator('#familyFindButton').click()
                expect(mobile.locator(f'#familyPerson-{ids["Mother"]}')).to_be_focused()
                if os.getenv('FAMILY_TREE_SCREENSHOT_DIR'):
                    mobile.locator('#familyHierarchy').screenshot(path=str(screenshots/'family-tree-mobile.png'))
                # A legacy parental cycle must not repeat cards or silently look
                # like an ordinary valid parent/child hierarchy.
                with app.app_context():
                    a=Person(tree_id=tree_id,surname='Cycle',name='One',gender='M')
                    b=Person(tree_id=tree_id,surname='Cycle',name='Two',gender='M')
                    db.session.add_all([a,b]);db.session.flush()
                    a.father_id=b.id;b.father_id=a.id
                    db.session.get(Person,ids['Independent']).name='Independent <img src=x onerror=window.familyXss=1>'
                    db.session.commit()
                desktop.goto(base+'/tree?view=tree_view')
                expect(desktop.locator('.family-person-card')).to_have_count(8)
                assert desktop.locator('#familyHierarchy img').count()==0
                assert desktop.evaluate('window.familyXss') is None
                expect(desktop.locator('.family-tree-warning')).to_be_visible()
                expect(desktop.locator('.family-link-conflict').first).to_be_visible()
                assert desktop.evaluate("new Set([...document.querySelectorAll('.family-person-card')].map(e=>e.dataset.personId)).size")==8
                assert not errors,errors
                browser.close()
                print('PASS: family hierarchy desktop/mobile, generations, two parents without child duplication, spouses, branches, filter isolation, profile navigation and zoom/search.')
        finally:
            server.shutdown();thread.join(timeout=3)


if __name__ == '__main__':
    main()
