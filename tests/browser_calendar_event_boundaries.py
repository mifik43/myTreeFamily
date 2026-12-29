"""The real mobile family calendar respects exact historical event boundaries."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from datetime import date
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-edit-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Marriage, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-edit-browser-') as tmp:
        temp=Path(tmp);cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost',
                        '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='edit-browser-only',
            WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None))
        password='browser-synthetic-pass'
        with app.app_context():
            owner=User(username='edit-owner',password_hash=generate_password_hash(password),is_confirmed=True,email='owner@example.invalid')
            editor=User(username='edit-editor',password_hash=generate_password_hash(password),is_confirmed=True,email='editor@example.invalid')
            for user in (owner,editor):user.account=Account(verified_email=user.email)
            db.session.add_all([owner,editor]);db.session.flush()
            tree=Tree(name='Synthetic shared family',user_id=owner.id);db.session.add(tree);db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'),TreePermission(user_id=editor.id,tree_id=tree.id,role='editor')])
            person=Person(tree_id=tree.id,surname='Fixture',name='Parent',gender='M',birth_year=1980,birth_month=2,birth_day=29,
                          death_year=2025,death_month=3,death_day=1)
            spouse=Person(tree_id=tree.id,surname='Fixture',name='Spouse',gender='F',birth_year=1981,birth_month=6,birth_day=15,
                          death_year=2025,death_month=3,death_day=1)
            db.session.add_all([person,spouse]);db.session.flush()
            db.session.add(Marriage(husband_id=person.id,wife_id=spouse.id,marriage_date=date(2000,2,29),divorce_date=date(2025,3,1)))
            foreign=Tree(name='Other family',user_id=owner.id);db.session.add(foreign);db.session.flush()
            db.session.add(Person(tree_id=foreign.id,surname='Foreign',name='Secret',gender='M',birth_year=1990,birth_month=2,birth_day=28))
            db.session.commit()
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path='/tree/calendar'
        try:
            with sync_playwright() as pw:
                args={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=pw.chromium.launch(**args)
                def login(username,width):
                    ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':width,'height':844})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page=ctx.new_page();page.goto(base+'/login');page.locator('[name=username]').fill(username);page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click();expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'));page.goto(base+path)
                    return ctx,page
                ctx,page=login('edit-editor',390)
                def calendar(year,month):
                    page.get_by_role('spinbutton',name='Год').fill(str(year))
                    page.get_by_role('combobox',name='Месяц').select_option(str(month))
                    page.get_by_role('button',name='Показать',exact=True).click()
                    expect(page.get_by_role('spinbutton',name='Год')).to_have_value(str(year))
                    expect(page.get_by_role('combobox',name='Месяц')).to_have_value(str(month))
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    assert 'Foreign Secret' not in page.content()
                calendar(2025,2)
                expect(page.get_by_text('День рождения · 29.02.1980',exact=True)).to_be_visible()
                expect(page.get_by_text('Годовщина свадьбы · 29.02.2000',exact=True)).to_be_visible()
                expect(page.locator('article .event-date').first).to_have_text('28.02')
                calendar(2025,6)
                expect(page.get_by_text('Дата рождения · 15.06.1981',exact=True)).to_be_visible()
                expect(page.get_by_text('День рождения · 15.06.1981',exact=True)).to_have_count(0)
                calendar(2026,2)
                expect(page.get_by_text('Дата рождения · 29.02.1980',exact=True)).to_be_visible()
                expect(page.get_by_text('Годовщина свадьбы · 29.02.2000',exact=True)).to_have_count(0)
                calendar(2026,3)
                expect(page.get_by_text('День памяти · 01.03.2025',exact=True)).to_have_count(2)
                calendar(2024,2)
                expect(page.locator('article .event-date').first).to_have_text('29.02')
                expect(page.get_by_text('Годовщина свадьбы · 29.02.2000',exact=True)).to_be_visible()
                ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: real mobile HTTPS calendar date/month controls, historical birthday and anniversary before death/divorce, after boundaries, leap day, private tree scope.')


if __name__=='__main__':
    main()
