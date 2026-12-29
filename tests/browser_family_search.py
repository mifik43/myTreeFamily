"""Large hierarchy search and return-to-search over HTTPS, using only synthetic people."""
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

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-hierarchy-search-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-hierarchy-search-') as tmp:
        temp=Path(tmp); cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost',
                        '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='hierarchy-search-browser-only',
            WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None))
        password='synthetic-search-only-pass'
        with app.app_context():
            owner=User(username='search-owner',password_hash=generate_password_hash(password),is_confirmed=True,email='owner@example.invalid')
            outsider=User(username='search-outsider',password_hash=generate_password_hash(password),is_confirmed=True,email='outside@example.invalid')
            owner.account=Account(verified_email=owner.email)
            db.session.add_all([owner,outsider]); db.session.flush()
            tree=Tree(name='Synthetic large hierarchy',user_id=owner.id)
            foreign=Tree(name='Foreign family',user_id=outsider.id)
            db.session.add_all([tree,foreign]);db.session.flush()
            db.session.add(TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'))
            for i in range(120):
                db.session.add(Person(tree_id=tree.id,surname='Синтетика',name=f'Персона{i:03}',gender='M',birth_year=1900+i%80))
            elder=Person(tree_id=tree.id,surname='Поздний',name='Михаил',gender='M',birth_year=1945)
            target=Person(tree_id=tree.id,surname='Поздний',name='Михаил',gender='M',birth_year=2001)
            yo=Person(tree_id=tree.id,surname='Фёдоров',name='Ёлка',gender='F',birth_year=2002)
            markup=Person(tree_id=tree.id,surname='Проверка',name='Синтетика <img src=x onerror=window.familyXss=1>',gender='M',birth_year=1998)
            db.session.add_all([elder,target,yo,markup,Person(tree_id=foreign.id,surname='Foreign',name='SecretPerson',gender='F')]);db.session.flush()
            target_id=target.id; yo_id=yo.id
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
                ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':390,'height':844},reduced_motion='reduce')
                ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                page=ctx.new_page();errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
                page.goto(base+'/login');page.locator('[name=username]').fill('search-owner');page.locator('[name=password]').fill(password)
                page.locator('#login-form button').click();expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'));page.goto(base+'/tree?view=tree_view')
                root=page.locator('#familyHierarchy');search=page.locator('#familyFindSearch');find=page.locator('#familyFind');show=page.locator('#familyFindButton');status=page.locator('#familyFindStatus');back=page.locator('#familyReturnToFind')
                expect(root.locator('.family-person-card')).to_have_count(124)
                expect(find.locator('option')).to_have_count(51)
                expect(status).to_contain_text('Найдено 124, показано 50')
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                expect(back).not_to_be_visible()
                search.fill('михаил');expect(status).to_contain_text('Найдено 2')
                expect(find.locator('option')).to_have_count(3);expect(show).to_be_disabled()
                labels=find.locator('option').all_text_contents()
                assert any('1945' in v and 'Ветвь' in v and 'Поколение' in v for v in labels),labels
                assert any('2001' in v and 'Ветвь' in v for v in labels),labels
                search.fill('2001 мИХАИЛ');expect(status).to_contain_text('Найдено 1');expect(show).to_be_enabled();expect(find).to_have_value(str(target_id))
                show.click();selected=root.locator(f'#familyPerson-{target_id}')
                expect(selected).to_be_focused();expect(selected).to_have_class(re.compile('family-highlight'));expect(back).to_be_visible()
                bounds=selected.bounding_box();assert bounds and bounds['y']>=-1 and bounds['y']+bounds['height']<=844+1,bounds
                back.click();expect(search).to_be_focused();expect(search).to_have_value('2001 мИХАИЛ');expect(back).not_to_be_visible()
                search.fill('елка федоров');search.press('Enter');expect(root.locator(f'#familyPerson-{yo_id}')).to_be_focused();expect(back).to_be_visible()
                back.click();search.fill('SecretPerson');expect(status).to_contain_text('никто не найден');expect(find).to_be_disabled();expect(show).to_be_disabled()
                search.fill('window.familyXss');expect(status).to_contain_text('Найдено 1');assert page.evaluate('window.familyXss') is None;assert root.locator('img').count()==0
                page.goto(base+'/tree?view=tree_view&search=%D0%81%D0%BB%D0%BA%D0%B0')
                expect(root.locator('.family-person-card')).to_have_count(1);search.fill('Михаил');expect(status).to_contain_text('никто не найден');expect(show).to_be_disabled()
                assert not errors,errors
                browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: 124-card hierarchy mobile search, bounded matches, same-name disambiguation, Cyrillic ё/е, focus and return, filtered/foreign scope, text safety.')


if __name__=='__main__':
    main()
