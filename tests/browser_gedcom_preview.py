"""Real HTTPS mobile-sized GEDCOM import workflow with synthetic data only."""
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
os.environ.update(SECRET_KEY='synthetic-gedcom-browser-secret', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, GedcomImportReceipt, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-gedcom-browser-') as tmp:
        temp = Path(tmp)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1',
                        '-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),
            SECRET_KEY='gedcom-browser-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
            SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=True, MAIL_ADMIN_IDS=set(), SITE_ADMIN_IDS=set(),
            UPLOAD_FOLDER=str(temp/'uploads'), AUDIO_FOLDER=str(temp/'audio'), DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test', YANDEX_MAPS_API_KEY=None))
        password='synthetic-browser-only-pass'
        with app.app_context():
            user=User(username='gedcom-fixture', password_hash=generate_password_hash(password),
                      is_confirmed=True, email='gedcom-fixture@example.test')
            user.account=Account(verified_email=user.email)
            db.session.add(user); db.session.flush()
            tree=Tree(name='Synthetic GEDCOM family',user_id=user.id)
            db.session.add(tree); db.session.flush()
            db.session.add(TreePermission(user_id=user.id,tree_id=tree.id,role='owner'))
            db.session.add(Person(tree_id=tree.id,surname='Existing',name='Synthetic',gender='M'))
            db.session.commit()
            tree_id=tree.id
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}'; app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True); thread.start()
        raw=b'0 HEAD\n0 @I1@ INDI\n1 NAME New /Example/\n1 SEX M\n0 TRLR'
        upload={'name':'synthetic.ged','mimeType':'text/plain','buffer':raw}
        try:
            with sync_playwright() as p:
                args={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=p.chromium.launch(**args)
                ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':390,'height':844})
                ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                page=ctx.new_page()
                page.goto(base+'/login'); page.locator('[name=username]').fill('gedcom-fixture'); page.locator('[name=password]').fill(password)
                page.locator('#login-form button').click(); expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                page.goto(base+'/tree/import/gedcom')
                page.locator('#gedcom_file').set_input_files(upload)
                page.get_by_role('button',name='Проверить файл').click()
                expect(page.get_by_role('heading',name='Предварительный просмотр')).to_be_visible()
                with app.app_context():
                    assert Person.query.filter_by(tree_id=tree_id).count()==1
                    assert GedcomImportReceipt.query.count()==0
                page.locator('#gedcom_file').set_input_files(upload)
                page.locator('#confirmed').check()
                page.get_by_role('button',name='Подтвердить импорт').click()
                expect(page).to_have_url(base+'/tree')
                with app.app_context():
                    assert Person.query.filter_by(tree_id=tree_id).count()==2
                    assert GedcomImportReceipt.query.count()==1
                page.goto(base+'/tree/import/gedcom')
                page.locator('#gedcom_file').set_input_files(upload)
                page.get_by_role('button',name='Проверить файл').click()
                expect(page.get_by_text('Этот точный файл уже был импортирован',exact=False)).to_be_visible()
                browser.close()
        finally:
            server.shutdown(); thread.join(timeout=5)
    print('PASS: HTTPS login, mobile preview without writes, confirmed import, exact-file replay refused.')


if __name__=='__main__':
    main()
