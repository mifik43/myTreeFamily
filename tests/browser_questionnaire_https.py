"""Actual mobile HTTPS: bearer questionnaire and authenticated review/links."""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(SECRET_KEY='synthetic-questionnaire-browser-secret', DATABASE_URL='sqlite://', MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, FamilySubmission, Notice, Person, Tree, TreePermission, User, db, utc_now


def main(baseline=False):
    with tempfile.TemporaryDirectory(prefix='synthetic-questionnaire-browser-') as tmp:
        temp = Path(tmp)
        cert, key = temp / 'cert.pem', temp / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///' + str(temp / 'fixture.db'),
            SECRET_KEY='questionnaire-browser-only', WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
            SESSION_COOKIE_SECURE=True, MAIL_SUPPRESS_SEND=True, SITE_ADMIN_IDS=set(), MAIL_ADMIN_IDS=set(),
            UPLOAD_FOLDER=str(temp/'photos'), DOCUMENT_FOLDER=str(temp/'documents'), AUDIO_FOLDER=str(temp/'audio'),
            MAIL_DEFAULT_SENDER='site@example.test', YANDEX_MAPS_API_KEY=None))
        password = 'browser-synthetic-pass'
        seed = 'synthetic-browser-only-opaque-bearer'
        with app.app_context():
            owner = User(username='survey-owner', password_hash=generate_password_hash(password), is_confirmed=True,
                         email='owner@example.invalid')
            guest_editor = User(username='survey-editor', password_hash=generate_password_hash(password), is_confirmed=True,
                                email='editor@example.invalid')
            for user in (owner, guest_editor):
                user.account = Account(verified_email=user.email)
            db.session.add_all([owner, guest_editor]); db.session.flush()
            tree = Tree(name='Synthetic survey family', user_id=owner.id)
            db.session.add(tree); db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id, tree_id=tree.id, role='owner'),
                                TreePermission(user_id=guest_editor.id, tree_id=tree.id, role='editor')])
            person = Person(tree_id=tree.id, surname='Hidden', name='InitialFixture', gender='M',
                            birth_city='Original confidential synthetic city')
            db.session.add(person); db.session.flush()
            if baseline:
                db.session.add(FamilySubmission(tree_id=tree.id, person_id=person.id, status='open',
                               token_digest=hashlib.sha256(seed.encode()).hexdigest(),
                               expires_at=utc_now() + timedelta(days=1)))
            db.session.commit()
            pid, tree_id = person.id, tree.id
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
                def context():
                    ctx = browser.new_context(ignore_https_errors=True, service_workers='block',
                                              viewport={'width':390,'height':844}, is_mobile=True, has_touch=True)
                    ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    return ctx
                def login(username):
                    ctx = context(); page = ctx.new_page(); page.goto(base+'/login')
                    page.locator('[name=username]').fill(username); page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                    return ctx, page
                owner_ctx, page = login('survey-owner')
                response = page.goto(base+'/tree/submissions')
                assert response.status == 200
                with page.expect_response(lambda r:r.request.method=='POST' and r.url==base+'/tree/submissions/link') as creating:
                    page.get_by_role('button',name='Создать анкету для новой персоны').click()
                if baseline:
                    assert creating.value.status == 400
                    print('BASELINE owner create link: HTTP 400, valid browser CSRF token but missing Referer')
                    link = base + '/questionnaire/' + seed
                else:
                    assert creating.value.status == 200
                    link = page.locator('#survey-link').input_value()
                    assert link.startswith(base+'/questionnaire/')
                    assert creating.value.headers['referrer-policy']=='no-referrer'
                visitor = context(); survey = visitor.new_page()
                response = survey.goto(link)
                assert response.status == 200
                assert response.headers['referrer-policy']=='no-referrer'
                assert 'no-store' in response.headers['cache-control']
                assert 'Original confidential synthetic city' not in survey.content()
                if not baseline:
                    survey.locator('[name=surname]').fill('NewSynthetic')
                    survey.locator('[name=name]').fill('SurveyFixture')
                    survey.locator('[name=gender]').select_option('F')
                    survey.locator('[name=birth_date]').fill('31.02.1991')
                    with survey.expect_response(lambda r:r.request.method=='POST' and r.url==link) as invalid:
                        survey.get_by_role('button',name='Отправить на проверку').click()
                    assert invalid.value.status == 400
                    expect(survey.locator('[name=name]')).to_have_value('SurveyFixture')
                    survey.locator('[name=birth_date]').fill('1991')
                else:
                    survey.locator('[name=name]').fill('Baseline fixture')
                headers = []
                survey.on('request', lambda req: headers.append(req.all_headers()) if req.method=='POST' and req.url==link else None)
                with survey.expect_response(lambda r:r.request.method=='POST' and r.url==link) as submitted:
                    survey.get_by_role('button',name='Отправить на проверку').click()
                assert headers and not headers[-1].get('referer')
                if baseline:
                    assert submitted.value.status == 400
                    with app.app_context():
                        assert FamilySubmission.query.one().status=='open'
                    print('BASELINE guest answer: HTTP 400, bearer remains open because browser intentionally sends no Referer')
                    visitor.close(); owner_ctx.close(); browser.close()
                    return
                assert submitted.value.status == 303
                expect(survey).to_have_url(base+'/questionnaire-sent')
                expect(survey.get_by_text('Спасибо!',exact=False)).to_be_visible()
                assert survey.goto(link).status == 410
                assert 'no-store' in submitted.value.headers['cache-control']
                assert submitted.value.headers['referrer-policy']=='no-referrer'
                with app.app_context():
                    assert FamilySubmission.query.one().status=='pending'
                    assert Person.query.count()==1
                page.goto(base+'/tree/submissions')
                page.get_by_role('link',name='Проверить').click()
                with page.expect_response(lambda r:r.request.method=='POST' and '/tree/submissions/' in r.url) as reviewing:
                    page.get_by_role('button',name='Создать карточку').click()
                assert reviewing.value.status == 302
                expect(page.get_by_role('heading',name='NewSynthetic SurveyFixture',exact=False)).to_be_visible()
                editor_ctx, editor = login('survey-editor')
                suggestion_path=f'/person/{pid}/suggest'
                editor.goto(base+suggestion_path)
                editor.locator('[name=birth_city]').fill('Suggested synthetic city')
                with editor.expect_response(lambda r:r.request.method=='POST' and r.url==base+suggestion_path) as suggestion:
                    editor.get_by_role('button',name='Отправить на проверку').click()
                assert suggestion.value.status == 302
                with app.app_context():
                    assert db.session.get(Person,pid).birth_city=='Original confidential synthetic city'
                    assert FamilySubmission.query.filter_by(status='pending').count()==1
                page.goto(base+'/tree/submissions')
                page.get_by_role('link',name='Проверить').click()
                with page.expect_response(lambda r:r.request.method=='POST' and '/tree/submissions/' in r.url) as reviewing:
                    page.get_by_role('button',name='Принять правку').click()
                assert reviewing.value.status == 302
                with app.app_context():
                    assert db.session.get(Person,pid).birth_city=='Suggested synthetic city'
                    assert FamilySubmission.query.filter_by(status='accepted').count()==2
                    assert all(item.answers is None for item in FamilySubmission.query.all())
                    assert Notice.query.filter_by(kind='decision',tree_id=tree_id).count()==1
                page.goto(base+'/tree/submissions')
                page.get_by_role('button',name='Создать анкету для новой персоны').click()
                expect(page.locator('#survey-link')).to_be_visible()
                revoked=page.locator('#survey-link').input_value()
                page.get_by_role('main').get_by_role('link',name='Анкеты и правки',exact=True).click()
                with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/revoke')) as revoke:
                    page.get_by_role('button',name='Отозвать').click()
                assert revoke.value.status == 302
                assert survey.goto(revoked).status == 410
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                visitor.close(); editor_ctx.close(); owner_ctx.close(); browser.close()
        finally:
            server.shutdown(); thread.join(timeout=5)
    print('PASS: mobile HTTPS private bearer answer, validation draft, one-use approval, authenticated suggestion/review and revocation without secret Referer.')


if __name__ == '__main__':
    main('--baseline' in sys.argv)
