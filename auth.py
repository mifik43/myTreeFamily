import re
import secrets
from flask_wtf.csrf import generate_csrf
from datetime import timedelta
from flask import current_app, Blueprint, render_template, redirect, url_for, request, flash, session
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from mailing import confirmation, deliver, notify_join, public_url, valid_email
from sqlalchemy.exc import IntegrityError
from models import (db, User, Tree, TreePermission, Person, Invite, MergeRequest,
                    AuditLog, Comment, MailSettings, utc_now)
from activity import log_event
from access import consume_invite
from accounts import account_for
from occasions import PREFERENCES, profile_options
from helpers import ROLE_NAMES, available_permissions, ensure_personal_tree

auth_bp = Blueprint('auth', __name__)


def user_reference_columns():
    """Include every declared user FK, including legacy owner/grant/actor rows."""
    return [column for table in db.metadata.tables.values() for column in table.columns
            if any(fk.target_fullname == 'user.id' for fk in column.foreign_keys)]


def reserve_legacy_ids(user):
    """Never reuse an ID still referenced by an older account.

    Legacy SQLite imports could contain orphan rows. PostgreSQL restores can
    also leave the user sequence behind existing IDs. Advance it only forward
    while holding the user-table writer lock; never reassign existing rows.
    """
    dialect = db.engine.dialect.name
    if dialect == 'postgresql':
        db.session.execute(db.text('LOCK TABLE "user" IN SHARE ROW EXCLUSIVE MODE'))
    columns = user_reference_columns()
    refs = db.union_all(*(db.select(db.func.max(col).label('uid')) for col in columns)).subquery()
    max_ref = db.session.scalar(db.select(db.func.max(refs.c.uid))) or 0
    max_id = db.session.scalar(db.select(db.func.max(User.id))) or 0
    high = max(max_ref, max_id)
    if dialect == 'sqlite' and max_ref > max_id:
        user.id = high + 1
    elif dialect == 'postgresql':
        seq = db.session.scalar(db.text("SELECT pg_get_serial_sequence('\"user\"', 'id')"))
        if seq:
            candidate = db.session.scalar(db.text('SELECT nextval(CAST(:seq AS regclass))'), {'seq': seq})
            if candidate <= high:
                candidate = high + 1
                db.session.scalar(db.text('SELECT setval(CAST(:seq AS regclass), :uid, true)'),
                                  {'seq': seq, 'uid': candidate})
            user.id = candidate


def has_legacy_references(uid):
    """Final fail-closed check before creating an account, tree or permission."""
    checks = [db.exists(db.select(col).where(col == uid)) for col in user_reference_columns()]
    return bool(db.session.scalar(db.select(db.or_(*checks))))


def clear_login_session():
    # Keep neither the previous user, their active tree, nor their CSRF token.
    # logout_user clears a legacy remember cookie if present.
    session.clear()
    logout_user()


@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    invite_token = request.args.get('invite', '').strip()
    invite = None
    if invite_token:
        invite = Invite.query.filter_by(token=invite_token).first()
        if not invite or invite.role not in ROLE_NAMES:
            return render_template('invite.html', invite=None), 410
        if current_user.is_authenticated:
            return redirect(url_for('access.accept_invite', token=invite_token))

    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        email = request.form.get('email', '').strip() or None
        surname = request.form.get('surname', '').strip() or None
        name = request.form.get('name', '').strip() or None
        gender = request.form.get('gender', 'M')
        maiden_name = request.form.get('maiden_name', '').strip() or None

        patronymic = request.form.get('patronymic', '').strip() or None
        if not username or not password or gender not in ('M', 'F'):
            flash('Проверьте логин, пароль и пол.', 'danger')
            return render_template('register.html', invite_token=invite_token)
        if not valid_email(email):
            flash('Укажите корректный адрес почты', 'danger')
            return render_template('register.html', invite_token=invite_token)

        if User.query.filter_by(username=username).first():
            flash('Пользователь с таким именем уже существует', 'danger')
            return render_template('register.html', invite_token=invite_token)
        if User.query.filter(db.func.lower(User.email) == email.lower()).first():
            flash('Пользователь с таким email уже существует', 'danger')
            return render_template('register.html', invite_token=invite_token)

        token = secrets.token_urlsafe(32)
        user = User(
            username=username,
            password_hash=generate_password_hash(password),
            email=email,
            surname=surname, name=name, gender=gender, maiden_name=maiden_name, patronymic=patronymic,
            confirmation_token=token,
            is_confirmed=False
        )
        reserve_legacy_ids(user)
        db.session.add(user)
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            flash('Не удалось создать учётную запись. Проверьте логин и почту, затем повторите попытку.', 'warning')
            return render_template('register.html', invite_token=invite_token)

        if has_legacy_references(user.id):
            db.session.rollback()
            current_app.logger.warning('Refused registration: allocated account ID still has legacy references.')
            flash('Не удалось безопасно создать учётную запись. Обратитесь к администратору.', 'warning')
            return render_template('register.html', invite_token=invite_token), 409

        account_for(user).session_key = secrets.token_urlsafe(24)
        if invite:
            consume_invite(invite, user.id)
        else:
            ensure_personal_tree(user)
        db.session.commit()

        # Registering another account in the same browser must not leave the
        # previous account's tree accessible to the new registrant.
        clear_login_session()

        if current_app.config['MAIL_SUPPRESS_SEND']:
            flash('Регистрация завершена. Отправка почты отключена. Для входа обратитесь к администратору за подтверждением.', 'info')
            return redirect(url_for('auth.login'))

        if confirmation(user):
            flash('Регистрация успешна! Проверьте почту для подтверждения адреса.', 'success')
        else:
            flash('Письмо не отправлено. Запросите подтверждение повторно позже.', 'warning')

        return redirect(url_for('auth.login'))

    return render_template('register.html', invite_token=invite_token,
                           invite_tree=invite.tree.name if invite else None, invite=invite)


@auth_bp.route('/confirm/<token>')
def confirm_email(token):
    user = User.query.filter_by(confirmation_token=token).first()
    if not user or not user.is_active or user.is_confirmed:
        flash('Неверная или устаревшая ссылка подтверждения.', 'danger')
        return redirect(url_for('auth.login'))

    user.is_confirmed = True
    account_for(user).verified_email = user.email
    user.confirmation_token = None
    db.session.commit()
    for permission in user.tree_permissions:
        if permission.tree and permission.tree.user_id != user.id and permission.role in ROLE_NAMES:
            notify_join(permission.tree, user)
    if current_user.is_authenticated and current_user.id != user.id:
        clear_login_session()
    flash('Ваш email подтверждён! Теперь вы можете войти.', 'success')
    return redirect(url_for('auth.login'))


@auth_bp.get('/login/session')
def login_session():
    # Только выдача токена для текущей сессии, без передачи учётных данных.
    return {'csrf_token': generate_csrf()}, 200, {'Cross-Origin-Resource-Policy': 'same-origin'}


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        user = User.query.filter_by(username=username).first()
        if user and check_password_hash(user.password_hash, password) and user.is_active:
            if not user.is_confirmed:
                flash('Ваш email ещё не подтверждён. Проверьте почту или запросите новое подтверждение.', 'warning')
                return render_template('login.html')
            account = account_for(user)
            account.last_seen = utc_now()
            if not account.session_key:
                account.session_key = secrets.token_urlsafe(24)
            log_event(None, 'login', 'Успешный вход', actor=user.id)
            db.session.commit()
            clear_login_session()
            login_user(user)
            perm = next(iter(available_permissions()), None)
            if perm:
                session['active_tree_id'] = perm.tree_id
            else:
                tree = ensure_personal_tree(user)
                db.session.commit()
                session['active_tree_id'] = tree.id
            token = request.args.get('invite')
            if token:
                return redirect(url_for('access.accept_invite', token=token))
            destination = request.args.get('next', '')
            if destination == url_for('auth.profile') or re.fullmatch(
                    r'/mail/event/[0-9]+/(?:members|requests|[0-9]+)', destination):
                return redirect(destination)
            return redirect(url_for('main.index'))
        flash('Неверное имя или пароль', 'danger')
    return render_template('login.html')


@auth_bp.route('/logout')
@login_required
def logout():
    clear_login_session()
    return redirect(url_for('auth.login'))


@auth_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    settings = current_user.mail_settings
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        if email and not valid_email(email):
            flash('Проверьте адрес электронной почты.', 'warning')
            return redirect(url_for('auth.profile'))
        if email and User.query.filter(db.func.lower(User.email) == email.lower(), User.id != current_user.id).first():
            flash('Этот email уже используется.', 'danger')
            return redirect(url_for('auth.profile'))
        if settings is None:
            settings = MailSettings(user_id=current_user.id)
            db.session.add(settings)
        settings.events = 'events' in request.form
        settings.announcements = 'announcements' in request.form
        if request.form.get('cancel_change') or not email:
            settings.pending_email = settings.change_token = settings.change_expires = None
        account = account_for(current_user)
        if 'calendar_settings' in request.form:
            for field in PREFERENCES:
                setattr(account, field, field in request.form)
        if not email:
            current_user.email = account.verified_email = account.reset_digest = None
        if email and (email != current_user.email or request.form.get('verify')) and not request.form.get('cancel_change'):
            token = secrets.token_urlsafe(32)
            link = public_url('auth.change_email', token=token)
            same = email == current_user.email
            subject = 'Подтверждение почты' if same else 'Подтверждение нового адреса'
            if deliver([email], subject,
                       f'Подтвердите адрес в течение часа по ссылке\n{link}\n'
                       'Если вы не запрашивали подтверждение, проигнорируйте письмо.'):
                settings.pending_email = email
                settings.change_token = token
                settings.change_expires = utc_now() + timedelta(hours=1)
                flash('Перейдите по ссылке в письме для подтверждения почты.' if same else
                      'Проверьте новую почту. До подтверждения действует прежний адрес.', 'info')
            else:
                flash('Письмо не отправлено. Адрес не изменён.', 'warning')
        db.session.commit()
        flash('Настройки уведомлений сохранены.', 'success')
        return redirect(url_for('auth.profile'))
    return render_template('profile.html', user=current_user, settings=settings, **profile_options())


@auth_bp.get('/confirm-address/<token>')
def change_email(token):
    settings = MailSettings.query.filter_by(change_token=token).first()
    if not settings or not settings.user.is_active or not settings.change_expires or settings.change_expires < utc_now():
        flash('Ссылка больше не действует.', 'warning')
    else:
        taken = User.query.filter(db.func.lower(User.email) == settings.pending_email.lower(),
                                  User.id != settings.user_id).first()
        if not taken:
            settings.user.email = settings.pending_email
            account = account_for(settings.user)
            account.verified_email = settings.pending_email
            account.reset_digest = None
        settings.pending_email = settings.change_token = settings.change_expires = None
        try:
            db.session.commit()
            flash('Этот адрес уже занят.' if taken else 'Адрес подтверждён.',
                  'warning' if taken else 'success')
        except IntegrityError:
            db.session.rollback()
            flash('Этот адрес уже занят.', 'warning')
    return redirect(url_for('auth.profile' if current_user.is_authenticated else 'auth.login'))


@auth_bp.route('/resend-confirmation', methods=['GET', 'POST'])
def resend_confirmation():
    if request.method == 'POST':
        if current_app.config['MAIL_SUPPRESS_SEND']:
            flash('Отправка почты отключена. Обратитесь к администратору.', 'info')
            return redirect(url_for('auth.login'))
        email = request.form.get('email', '').strip()
        user = User.query.filter(db.func.lower(User.email) == email.lower(),
                                 User.is_confirmed.is_(False)).first()
        if user and user.is_active and valid_email(email):
            if not user.confirmation_token:
                user.confirmation_token = secrets.token_urlsafe(32)
                db.session.commit()
            confirmation(user)
        flash('Если адрес ожидает подтверждения, проверьте почту. Повторное письмо можно запросить через минуту.', 'info')
        return redirect(url_for('auth.login'))
    return render_template('resend_confirmation.html')
