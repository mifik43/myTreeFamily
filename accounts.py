"""Сеансы, восстановление доступа и смена пароля."""
import hashlib
import secrets
from datetime import timedelta

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, url_for, g)
from flask_login import current_user, login_required, logout_user
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import csrf
from mailing import deliver, public_url, valid_email
from models import Account, User, db, utc_now

accounts_bp = Blueprint('accounts', __name__)
RESET_TTL = timedelta(minutes=30)


def account_for(user):
    if user.account is None:
        user.account = Account()
    return user.account


def invalidate(user):
    account = account_for(user)
    account.session_key = secrets.token_urlsafe(24)
    account.reset_digest = None
    if user.mail_settings:
        settings = user.mail_settings
        settings.pending_email = settings.change_token = settings.change_expires = None


@accounts_bp.before_app_request
def activity():
    if request.endpoint == 'static' or not current_user.is_authenticated:
        return
    account = account_for(current_user)
    now = utc_now()
    if not account.last_seen or now - account.last_seen > timedelta(minutes=10):
        account.last_seen = now
        try:
            db.session.commit()
        except IntegrityError:  # параллельный первый запрос
            db.session.rollback()


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def send_reset(user):
    if (not user or not user.is_confirmed or not valid_email(user.email)
            or not user.account or user.account.verified_email != user.email
            or current_app.config['MAIL_SUPPRESS_SEND']):
        return False
    token = secrets.token_urlsafe(32)
    now = utc_now()
    email = user.email
    changed = Account.query.filter(
        Account.user_id == user.id, Account.blocked.is_(False), Account.verified_email == email,
        db.or_(Account.reset_sent.is_(None), Account.reset_sent < now - timedelta(minutes=1))
    ).update(dict(reset_digest=digest(token), reset_sent=now), synchronize_session=False)
    db.session.commit()
    if not changed:
        return False
    link = public_url('accounts.reset', token=token)
    return bool(deliver([email], 'Восстановление пароля',
                        f'Чтобы задать новый пароль, откройте ссылку в течение 30 минут.\n{link}\n\n'
                        'Если вы не просили сменить пароль, проигнорируйте письмо.'))


@accounts_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot():
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        if valid_email(email):
            users = User.query.filter(db.func.lower(User.email) == email.lower()).limit(2).all()
            if len(users) == 1:
                send_reset(users[0])
        flash('Если адрес подтверждён и доступен для восстановления, на него придёт письмо. '
              'Повторный запрос возможен через минуту.', 'info')
        return redirect(url_for('auth.login'))
    return render_template('password.html', mode='forgot')


def new_password():
    value = request.form.get('password', '')
    if not 10 <= len(value) <= 256:
        flash('Введите от 10 до 256 символов.', 'warning')
    elif value != request.form.get('repeat'):
        flash('Пароли не совпадают.', 'warning')
    else:
        return value


def replace_password(user, password):
    notify = user.account and user.account.verified_email == user.email and valid_email(user.email)
    user.password_hash = generate_password_hash(password)
    invalidate(user)
    db.session.commit()
    if notify:
        deliver([user.email], 'Пароль изменён',
                'Пароль на сайте «Семейное древо» изменён. Все сеансы завершены. '
                'Если вы этого не делали, обратитесь к администратору.')
    logout_user()
    flash('Пароль изменён. Войдите снова.', 'success')
    return redirect(url_for('auth.login'))


def reset_account_query(token):
    return Account.query.filter(Account.reset_digest == digest(token),
                                Account.reset_sent > utc_now() - RESET_TTL,
                                Account.blocked.is_(False))


def valid_reset_account(account):
    return bool(account and account.user.is_confirmed and account.verified_email
                and account.verified_email == account.user.email)


def reset_page(mode='reset', status=200, **context):
    # Never disclose the email reset bearer via Referer. FamilyCSRFProtect
    # still validates the session token and rejects explicit foreign origins.
    return render_template('password.html', mode=mode, **context), status, {
        'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
        'X-Robots-Tag': 'noindex, nofollow'}


def retry_reset_form(token, missing_cookie=False):
    # Called only by the CSRF error handler. Never process submitted passwords
    # or consume the single-use token on this path.
    account = reset_account_query(token).first() if token else None
    if not valid_reset_account(account):
        return reset_page(mode='expired', status=410)
    return reset_page(status=400, retry=True, missing_cookie=missing_cookie)


@accounts_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset(token):
    if request.method == 'POST' and current_app.config.get('WTF_CSRF_ENABLED', True) and not getattr(g, 'csrf_valid', False):
        csrf.protect()
    query = reset_account_query(token)
    account = query.first()
    if not valid_reset_account(account):
        return reset_page(mode='expired', status=410)
    if request.method == 'POST':
        password = new_password()
        if password:
            if query.update(dict(reset_digest=None), synchronize_session=False) != 1:
                return reset_page(mode='expired', status=410)
            response = replace_password(account.user, password)
            response.headers['Referrer-Policy'] = 'no-referrer'
            response.headers['X-Robots-Tag'] = 'noindex, nofollow'
            response.headers['Cache-Control'] = 'private, no-store'
            return response
    return reset_page()


@accounts_bp.route('/profile/password', methods=['GET', 'POST'])
@login_required
def change():
    if request.method == 'POST':
        if check_password_hash(current_user.password_hash, request.form.get('current', '')):
            password = new_password()
            if password:
                return replace_password(current_user, password)
        else:
            flash('Текущий пароль неверен.', 'warning')
    return render_template('password.html', mode='change')
