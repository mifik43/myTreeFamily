"""Authenticated, text-only developer feedback; no family data is collected."""
import hashlib
import hmac
import os
import sqlite3
import time
import unicodedata
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from mailing import deliver, valid_email

feedback_bp = Blueprint('developer_feedback', __name__)
SUBJECT_LIMIT = 120
MESSAGE_LIMIT = 4000
REQUEST_LIMIT = 64 * 1024
WINDOW_SECONDS = 3600
ACCOUNT_INTERVAL = 60
ACCOUNT_LIMIT = 5
SITE_LIMIT = 30


def recipient():
    value = current_app.config.get('DEVELOPER_FEEDBACK_TO', '')
    # The address is configured by the operator and never comes from the
    # request or from family information. No fallback to a user address.
    if isinstance(value, str) and valid_email(value) and not current_app.config['MAIL_SUPPRESS_SEND']:
        return value
    return None


def rate_path():
    value = current_app.config.get('DEVELOPER_FEEDBACK_RATE_FILE')
    return Path(value) if value else Path(current_app.instance_path) / 'developer-feedback-rate.sqlite3'


def rate_key(account_id):
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode('utf-8')
    return hmac.new(secret, f'developer-feedback:{account_id}'.encode(), hashlib.sha256).hexdigest()


def reserve_attempt(path, account_key, now=None):
    """Atomically reserve one SMTP attempt across workers on this host.

    The small separate SQLite file contains only opaque account keys and
    timestamps. Failed sends consume a slot as well; no text is stored here.
    Return seconds until another attempt is allowed, or zero when reserved.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db = sqlite3.connect(path, timeout=2.0)
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time.time()) if now is None else int(now)
            db.execute('CREATE TABLE IF NOT EXISTS attempts (account_key TEXT NOT NULL, created INTEGER NOT NULL)')
            db.execute('DELETE FROM attempts WHERE created <= ?', (now - WINDOW_SECONDS,))
            count, first, last = db.execute(
                'SELECT count(*), min(created), max(created) FROM attempts WHERE account_key = ?',
                (account_key,)).fetchone()
            site_count, site_first = db.execute('SELECT count(*), min(created) FROM attempts').fetchone()
            wait = max(0, last + ACCOUNT_INTERVAL - now if last is not None else 0,
                       first + WINDOW_SECONDS - now if count >= ACCOUNT_LIMIT else 0,
                       site_first + WINDOW_SECONDS - now if site_count >= SITE_LIMIT else 0)
            if wait:
                return wait
            db.execute('INSERT INTO attempts(account_key, created) VALUES (?, ?)', (account_key, now))
        return 0
    finally:
        db.close()


def page(*, status=200, subject='', message='', error=None, wait=0):
    headers = {'Retry-After': str(wait)} if wait else {}
    return render_template('developer_feedback.html', available=bool(recipient()),
                           subject=subject, message=message, error=error,
                           subject_limit=SUBJECT_LIMIT, message_limit=MESSAGE_LIMIT), status, headers


def subject_valid(value):
    return (len(value) <= SUBJECT_LIMIT and bool(value.strip()) and
            not any(unicodedata.category(c) in ('Cc', 'Cf', 'Zl', 'Zp', 'Cs') for c in value))


def message_valid(value):
    return (len(value) <= MESSAGE_LIMIT and bool(value.strip()) and
            not any(unicodedata.category(c) in ('Cc', 'Cs') and c not in '\n\t' for c in value))


@feedback_bp.route('/developer-feedback', methods=['GET', 'POST'])
@login_required
def compose():
    if not current_user.is_active or not current_user.is_confirmed:
        abort(403)
    if request.method == 'GET':
        return page()
    # The only supported request is the normal text form. CSRF protection
    # stays global and the request limit applies before any multipart parsing.
    if request.mimetype != 'application/x-www-form-urlencoded':
        return page(status=415, error='Допускается только текстовое сообщение без вложений.')
    fields = request.form
    subject = fields.get('subject', '')
    message = fields.get('message', '').replace('\r\n', '\n').replace('\r', '\n')
    allowed = {'subject', 'message', current_app.config['WTF_CSRF_FIELD_NAME']}
    if (set(fields) - allowed or any(len(fields.getlist(k)) != 1 for k in ('subject', 'message'))):
        return page(status=400, error='Проверьте поля формы и отправьте сообщение повторно.')
    if not subject_valid(subject) or not message_valid(message):
        return page(status=400, subject=subject[:SUBJECT_LIMIT], message=message[:MESSAGE_LIMIT],
                    error=f'Введите тему (до {SUBJECT_LIMIT} символов) и текст (до {MESSAGE_LIMIT} символов) без управляющих символов.')
    subject, message = subject.strip(), message.strip()
    address = recipient()
    if not address:
        return page(status=503, subject=subject, message=message,
                    error='Почтовый канал пока не настроен или отключён. Сообщение не отправлено.')
    try:
        wait = reserve_attempt(rate_path(), rate_key(current_user.id))
    except (OSError, sqlite3.Error) as error:
        # Fail closed if rate state is unavailable. Neither the text nor the
        # recipient nor the local database location belongs in logs.
        current_app.logger.error('Ограничение обратной связи недоступно (%s)', type(error).__name__)
        return page(status=503, subject=subject, message=message,
                    error='Отправка временно недоступна. Сообщение не отправлено, попробуйте позже.')
    if wait:
        return page(status=429, subject=subject, message=message, wait=wait,
                    error='Слишком частая отправка. Повторите попытку позже.')
    # The existing SMTP transport validates the fixed address, uses the
    # configured secure channel and returns the number of accepted messages.
    # No family/account/session identifiers or reply addresses are appended.
    if not deliver([address], 'myTreeFamily · Обратная связь: ' + subject, message):
        return page(status=503, subject=subject, message=message,
                    error='Отправку не удалось подтвердить. Текст сохранён в форме; повторите попытку позднее.')
    flash('Сообщение принято почтовым сервером. Спасибо за обратную связь!', 'success')
    return redirect(url_for('developer_feedback.compose'), code=303)
