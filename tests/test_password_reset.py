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
        # no-referrer caused Flask-WTF's HTTPS strict check to reject even
        # a valid submitted token. The browser now sends the origin only.
        self.assertEqual(form.headers['Referrer-Policy'], 'strict-origin')
        self.assertIn('no-store', form.headers['Cache-Control'])
        response = self.client.post(
            link, base_url=ORIGIN, headers={'Referer': ORIGIN + '/'},
            data={'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/login'))
        self.assertEqual(response.headers['Referrer-Policy'], 'strict-origin')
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
        self.assertEqual(expired.headers['Referrer-Policy'], 'strict-origin')

    def test_csrf_rejection_retries_form_without_password_or_token_consumption(self):
        link = self.request_reset()
        form = self.client.get(link, base_url=ORIGIN)
        data = {'password': NEW_PASSWORD, 'repeat': NEW_PASSWORD, 'csrf_token': csrf_token(form)}
        for headers in ({}, {'Referer': 'https://other.example.test/'}):
            failed = self.client.post(link, base_url=ORIGIN, headers=headers, data=data)
            self.assertEqual(failed.status_code, 400)
            self.assertIn('Пароль не изменён', failed.text)
            self.assertNotIn(NEW_PASSWORD, failed.text)
            self.assertIn('Сохранить пароль', failed.text)
            self.assertEqual(failed.headers['Referrer-Policy'], 'strict-origin')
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
