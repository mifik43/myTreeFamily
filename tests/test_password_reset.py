"""HTTPS password reset regression with real CSRF and synthetic mail/DB only."""
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import check_password_hash, generate_password_hash

from app import create_app
from models import Account, User, db


ORIGIN = 'https://family.test'
OLD_PASSWORD = 'synthetic-old-password'
NEW_PASSWORD = 'synthetic-new-password'


def csrf_token(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]


class PasswordResetHttpsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        mail_patch = patch('accounts.deliver', return_value=1)
        self.deliver = mail_patch.start()
        self.addCleanup(mail_patch.stop)
        self.app = create_app(dict(
            TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://', SECRET_KEY='isolated-reset-test',
            WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True, SESSION_COOKIE_SECURE=True,
            MAIL_SUPPRESS_SEND=False, MAIL_ADMIN_IDS=set(), SITE_ADMIN_IDS=set(),
            MAIL_DEFAULT_SENDER='site@example.test', PUBLIC_BASE_URL=ORIGIN,
            UPLOAD_FOLDER=temp.name, AUDIO_FOLDER=str(Path(temp.name) / 'audio'),
            DOCUMENT_FOLDER=str(Path(temp.name) / 'documents'), YANDEX_MAPS_API_KEY=None,
        ))
        with self.app.app_context():
            self.addCleanup(db.engine.dispose)
            user = User(username='reset-account', password_hash=generate_password_hash(OLD_PASSWORD),
                        is_confirmed=True, email='reset@example.test')
            user.account = Account(verified_email=user.email)
            db.session.add(user)
            db.session.commit()
            self.user_id = user.id
            self.session_key = user.account.session_key
        self.client = self.app.test_client()

    def request_reset(self):
        form = self.client.get('/forgot-password', base_url=ORIGIN)
        response = self.client.post('/forgot-password', base_url=ORIGIN,
                                    headers={'Referer': ORIGIN + '/'},
                                    data={'email': 'reset@example.test', 'csrf_token': csrf_token(form)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.deliver.call_count, 1)
        self.assertEqual(self.deliver.call_args.args[0], ['reset@example.test'])
        link = re.search(r'/reset-password/[-_a-zA-Z0-9]+', self.deliver.call_args.args[2])[0]
        self.assertTrue(link)
        return link

    def assert_password_not_changed(self):
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(check_password_hash(user.password_hash, OLD_PASSWORD))
            self.assertFalse(check_password_hash(user.password_hash, NEW_PASSWORD))
            self.assertIsNotNone(user.account.reset_digest)
            self.assertEqual(user.account.session_key, self.session_key)
        self.assertEqual(self.deliver.call_count, 1)

    def test_https_reset_with_origin_only_referer(self):
        link = self.request_reset()
        form = self.client.get(link, base_url=ORIGIN)
        self.assertEqual(form.status_code, 200)
        # The reset token must never be disclosed in Referer. A legitimate
        # client that does send the public origin still works.
        self.assertEqual(form.headers['Referrer-Policy'], 'no-referrer')
        self.assertIn('no-store', form.headers['Cache-Control'])
        response = self.client.post(
            link, base_url=ORIGIN, headers={'Referer': ORIGIN + '/'},
            data={'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/login'))
        self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
        self.assertIn('no-store', response.headers['Cache-Control'])
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(check_password_hash(user.password_hash, NEW_PASSWORD))
            self.assertFalse(check_password_hash(user.password_hash, OLD_PASSWORD))
            self.assertIsNone(user.account.reset_digest)
            self.assertNotEqual(user.account.session_key, self.session_key)
        self.assertEqual(self.deliver.call_count, 2)
        expired = self.client.get(link, base_url=ORIGIN)
        self.assertEqual(expired.status_code, 410)
        self.assertIn('Запросить новую ссылку', expired.text)
        self.assertEqual(expired.headers['Referrer-Policy'], 'no-referrer')

    def test_csrf_rejection_retries_form_without_password_or_token_consumption(self):
        link = self.request_reset()
        form = self.client.get(link, base_url=ORIGIN)
        data = {'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)}
        for headers in (
            {'Referer': 'https://other.example.test/'},
            {'Origin': 'https://other.example.test'},
            {'Origin': 'https://other.example.test', 'Referer': ORIGIN + '/'},
            {'Origin': ORIGIN, 'Referer': 'https://other.example.test/'},
            {'Origin': ORIGIN, 'Sec-Fetch-Site': 'cross-site'},
            {'Origin': 'null', 'Sec-Fetch-Site': 'same-site'},
            {'Origin': 'https://family.test.evil.test'},
            {'Origin': 'https://family.test:8443'},
            {'Origin': 'https://family.test@other.example.test'},
            {'Origin': 'https://family.test/not-an-origin'},
        ):
            failed = self.client.post(link, base_url=ORIGIN, headers=headers, data=data)
            self.assertEqual(failed.status_code, 400)
            self.assertIn('Пароль не изменён', failed.text)
            self.assertNotIn(NEW_PASSWORD, failed.text)
            self.assertIn('Сохранить пароль', failed.text)
            self.assertEqual(failed.headers['Referrer-Policy'], 'no-referrer')
            self.assertIn('no-store', failed.headers['Cache-Control'])
            self.assert_password_not_changed()

        # A stale/new browser session also fails closed, but gets a fresh form
        # instead of a generic prompt to copy the password or refresh the URL.
        new_browser = self.app.test_client()
        failed = new_browser.post(link, base_url=ORIGIN, headers={'Referer': ORIGIN + '/'}, data=data)
        self.assertEqual(failed.status_code, 400)
        self.assertIn('Браузер не передал cookie', failed.text)
        self.assertNotIn(NEW_PASSWORD, failed.text)
        self.assert_password_not_changed()
        csrf = new_browser.get('/login/session', base_url=ORIGIN)
        self.assertEqual(csrf.status_code, 200)
        self.assertIn('no-store', csrf.headers['Cache-Control'])
        success = new_browser.post(
            link, base_url=ORIGIN, headers={'Referer': ORIGIN + '/'},
            data=dict(data, csrf_token=csrf.json['csrf_token']),
        )
        self.assertEqual(success.status_code, 302)
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(check_password_hash(user.password_hash, NEW_PASSWORD))
            self.assertIsNone(user.account.reset_digest)


    def test_https_reset_without_referer_in_fresh_browser(self):
        link = self.request_reset()
        visitor = self.app.test_client()
        form = visitor.get(link, base_url=ORIGIN)
        self.assertEqual(form.status_code, 200)
        self.assertEqual(form.headers['Referrer-Policy'], 'no-referrer')
        self.assertEqual(form.headers['X-Robots-Tag'], 'noindex, nofollow')
        # Copied mailed URL, no previous session. Privacy/browser policy may
        # omit both Referer and Origin. The valid synchronizer token is enough.
        response = visitor.post(link, base_url=ORIGIN,
                                data={'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(check_password_hash(user.password_hash, NEW_PASSWORD))
            self.assertIsNone(user.account.reset_digest)
        self.assertEqual(self.deliver.call_count, 2)
        self.assertEqual(visitor.get(link, base_url=ORIGIN).status_code, 410)

    def test_public_origin_works_behind_reverse_proxy(self):
        link = self.request_reset()
        # Simulate the Host/scheme seen inside the reverse proxy; no arbitrary
        # forwarded headers are trusted. Browser origin is configured public URL.
        internal = 'https://backend.internal:8443'
        visitor = self.app.test_client()
        form = visitor.get(link, base_url=internal)
        data = {'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)}
        failed = visitor.post(link, base_url=internal, headers={'Origin': 'https://evil.test', 'X-Forwarded-Host': 'evil.test'}, data=data)
        self.assertEqual(failed.status_code, 400)
        self.assert_password_not_changed()
        response = visitor.post(link, base_url=internal, headers={'Origin': ORIGIN, 'Sec-Fetch-Site': 'same-origin'}, data=data)
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertTrue(check_password_hash(db.session.get(User, self.user_id).password_hash, NEW_PASSWORD))

    def test_null_origin_without_referer_still_requires_signed_session_token(self):
        link = self.request_reset()
        visitor = self.app.test_client()
        form = visitor.get(link, base_url=ORIGIN)
        headers = {'Origin': 'null', 'Sec-Fetch-Site': 'same-origin'}
        for invalid in (None, '', 'not-a-token'):
            data = {'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD}
            if invalid is not None:
                data['csrf_token'] = invalid
            failed = visitor.post(link, base_url=ORIGIN, headers=headers, data=data)
            self.assertEqual(failed.status_code, 400)
            self.assertNotIn(NEW_PASSWORD, failed.text)
            self.assert_password_not_changed()
        data = {'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)}
        self.app.config['WTF_CSRF_TIME_LIMIT'] = -1
        failed = visitor.post(link, base_url=ORIGIN, headers=headers, data=data)
        self.assertEqual(failed.status_code, 400)
        self.assert_password_not_changed()
        self.app.config['WTF_CSRF_TIME_LIMIT'] = 3600
        response = visitor.post(link, base_url=ORIGIN, headers=headers, data=data)
        self.assertEqual(response.status_code, 302)

    def test_other_https_forms_keep_strict_referrer_check(self):
        form = self.client.get('/login', base_url=ORIGIN)
        data = {'username': 'reset-account', 'password': OLD_PASSWORD, 'csrf_token': csrf_token(form)}
        failed = self.client.post('/login', base_url=ORIGIN, data=data)
        self.assertEqual(failed.status_code, 400)
        response = self.client.post('/login', base_url=ORIGIN, headers={'Referer': ORIGIN + '/'}, data=data)
        self.assertEqual(response.status_code, 302)
