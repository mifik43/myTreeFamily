"""Real HTTPS copied-email-link reset, mock mail, isolated synthetic DB only.
Works even when Referer is suppressed, a proxy presents an internal Host, and
an otherwise cookie-enabled browser loses its session once before submission.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server, WSGIRequestHandler
from werkzeug.security import generate_password_hash, check_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-browser-only-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')
from app import create_app
from models import Account, User, db

OLD='synthetic-old-password';NEW='synthetic-new-password';EMAIL='reset-fixture@example.test'


class QuietHandler(WSGIRequestHandler):
    def log_request(self,*args,**kwargs):pass  # never print even fixture reset URLs


with tempfile.TemporaryDirectory(prefix='family-reset-browser-') as tmp:
    temp=Path(tmp);cert=temp/'cert.pem';key=temp/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],
                   check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='browser-only-not-production',
        WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=False,MAIL_ADMIN_IDS=set(),SITE_ADMIN_IDS=set(),
        MAIL_DEFAULT_SENDER='site@example.test',UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),YANDEX_MAPS_API_KEY=None))
    with app.app_context():
        user=User(username='reset-visitor',password_hash=generate_password_hash(OLD),is_confirmed=True,email=EMAIL)
        user.account=Account(verified_email=EMAIL);db.session.add(user);db.session.commit();uid=user.id;old_session_key=user.account.session_key
    # The browser sees the public URL; Flask sees an internal proxy Host for
    # reset requests. Do not send traffic to any external service.
    def proxy(environ,start_response):
        if environ['PATH_INFO'].startswith('/reset-password/'):
            environ=environ.copy();environ.update(HTTP_HOST='backend.internal:8443',SERVER_NAME='backend.internal',SERVER_PORT='8443',**{'wsgi.url_scheme':'https'})
        return app(environ,start_response)
    server=make_server('127.0.0.1',0,proxy,threaded=True,ssl_context=(str(cert),str(key)),request_handler=QuietHandler)
    base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
    thread=Thread(target=server.serve_forever,daemon=True);thread.start();mail=[]
    def synthetic_mail(recipients,subject,body):
        assert recipients==[EMAIL];mail.append((subject,body));return 1
    try:
        with patch('accounts.deliver',side_effect=synthetic_mail),sync_playwright() as p:
            kwargs={'headless':True,'args':['--no-sandbox']}
            if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):kwargs['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
            browser=p.chromium.launch(**kwargs);errors=[]
            def page():
                ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':390,'height':844})
                ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                pg=ctx.new_page();pg.on('pageerror',lambda e:errors.append(str(e)));return pg
            def login(pg,password):
                pg.goto(base+'/login');pg.locator('input[name=username]').fill('reset-visitor');pg.locator('input[name=password]').fill(password)
                pg.locator('#login-form button').click();expect(pg).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'));pg.wait_for_load_state()
            old_session=page();login(old_session,OLD);old_session.goto(base+'/profile');expect(old_session).to_have_url(base+'/profile')
            requester=page();requester.goto(base+'/forgot-password');requester.locator('input[name=email]').fill(EMAIL);requester.locator('#password-form button').click();expect(requester).to_have_url(base+'/login')
            assert len(mail)==1;link=re.search(r'https://127\.0\.0\.1:\d+/reset-password/[-_a-zA-Z0-9]+',mail[0][1])[0]
            # Visitor pastes email URL in a different browser/session.
            visitor=page();observed=[];refreshes=[]
            def observe_reset(route):
                if route.request.method=='POST':
                    headers=route.request.all_headers();observed.append(dict(referer=bool(headers.get('referer')),origin=headers.get('origin'),fetch_site=headers.get('sec-fetch-site')))
                route.continue_()
            def observe_refresh(route):
                assert route.request.method=='GET' and route.request.post_data is None
                refreshes.append(True);route.continue_()
            visitor.route('**/reset-password/*',observe_reset);visitor.route('**/login/session',observe_refresh)
            result=visitor.goto(link);assert result.status==200 and result.headers['referrer-policy']=='no-referrer'
            expect(visitor.locator('#password-form')).to_be_visible();visitor.locator('input[name=password]').fill(NEW);visitor.locator('input[name=repeat]').fill(NEW)
            visitor.context.clear_cookies() # transient lost session before clicking Save
            visitor.locator('#password-form button').click();expect(visitor).to_have_url(base+'/login');expect(visitor.locator('body')).to_contain_text('Пароль изменён')
            assert refreshes and observed and not observed[0]['referer'], observed
            assert observed[0]['origin'] in (None,'null',base),observed
            with app.app_context():
                user=db.session.get(User,uid);assert check_password_hash(user.password_hash,NEW) and not check_password_hash(user.password_hash,OLD)
                assert user.account.reset_digest is None and user.account.session_key!=old_session_key
            assert len(mail)==2
            old_session.goto(base+'/profile');expect(old_session).to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
            expired=visitor.goto(link);assert expired.status==410;expect(visitor.locator('body')).to_contain_text('Запросить новую ссылку')
            login(visitor,NEW);visitor.goto(base+'/profile');expect(visitor).to_have_url(base+'/profile')
            assert not errors,errors
            print('PASS: real mobile HTTPS reset from copied email URL, no Referer, reverse proxy, lost session refreshed, password changed, old login revoked, one-use link.')
            browser.close()
    finally:
        server.shutdown();thread.join(timeout=3)
