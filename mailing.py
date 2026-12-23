"""Служебные письма и подтверждаемая рассылка с раздельной доставкой."""
import hashlib
import json
import re
import secrets
from datetime import timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from smtplib import SMTPRecipientsRefused

import click
from flask import (Blueprint, abort, current_app, flash, has_request_context, redirect, render_template,
                   request, session, url_for)
from flask_login import current_user, login_required
from flask_mail import BadHeaderError, Message
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError

from extensions import mail
from notifications import members, publish
from helpers import ROLE_NAMES, available_permissions, get_active_tree
from models import Comment, MailBatch, MailSettings, TreePermission, User, db, utc_now

mail_bp = Blueprint('mailing', __name__)


def valid_email(value):
    if not value or len(value) > 120 or re.search(r'[\s,;<>\x00-\x1f]', value):
        return False
    try:
        address = Address(addr_spec=value)
        return bool(address.username and address.domain and address.addr_spec == value)
    except (ValueError, IndexError, HeaderParseError):
        return False


def public_url(endpoint, **kwargs):
    if has_request_context():
        path = url_for(endpoint, **kwargs)
    else:
        path = current_app.url_map.bind('localhost').build(endpoint, kwargs)
    return current_app.config['PUBLIC_BASE_URL'].rstrip('/') + path


def deliver(addresses, subject, body):
    """Число принятых SMTP писем. Один адрес в каждом письме."""
    if current_app.config['MAIL_SUPPRESS_SEND'] or not addresses:
        return 0
    accepted = 0
    try:
        with mail.connect() as smtp:
            for address in addresses:
                if not valid_email(address):
                    continue
                try:
                    smtp.send(Message(subject, recipients=[address], body=body))
                    accepted += 1
                except SMTPRecipientsRefused:
                    current_app.logger.warning('SMTP отклонил адрес получателя')
    except (OSError, ValueError, BadHeaderError) as error:
        # Ответы SMTP могут содержать адреса, не записываем их в журнал.
        current_app.logger.error('Не удалось отправить письмо (%s)', type(error).__name__)
    return accepted


def confirmation(user):
    settings = user.mail_settings
    if settings and settings.last_confirmation_at and utc_now() - settings.last_confirmation_at < timedelta(minutes=1):
        return False
    link = public_url('auth.confirm_email', token=user.confirmation_token)
    body = (f'Здравствуйте!\n\nПодтвердите регистрацию на сайте «Семейное древо» по ссылке\n{link}'
            '\n\nЕсли вы не регистрировались, проигнорируйте это письмо.')
    if not deliver([user.email], 'Подтверждение регистрации', body):
        return False
    if settings is None:
        settings = MailSettings(user_id=user.id)
        db.session.add(settings)
    settings.last_confirmation_at = utc_now()
    db.session.commit()
    return True


def subscribers(category, tree_id=None):
    query = User.query.outerjoin(MailSettings).filter(
        User.is_confirmed.is_(True), User.email.is_not(None), ~User.account.has(blocked=True),
        db.or_(MailSettings.user_id.is_(None), category.is_(True)))
    if tree_id is not None:
        query = query.filter(User.tree_permissions.any(db.and_(
            TreePermission.tree_id == tree_id,
            TreePermission.role.in_([*ROLE_NAMES, 'owner']))))
    return query.order_by(User.username)


def with_footer(body):
    return body + '\n\nСемейное древо\nНастроить уведомления или отписаться\n' + public_url('auth.profile')


def notify(ids, subject, text, tree_id, event):
    if not ids:
        return
    publish(ids, subject, text, tree_id, event)
    if current_app.config['MAIL_SUPPRESS_SEND']:
        return
    users = subscribers(MailSettings.events, tree_id).filter(User.id.in_(ids))
    link = public_url('mailing.open_event', tree_id=tree_id, event=event)
    addresses = {u.email for u in users if valid_email(u.email)}
    deliver(addresses, subject, with_footer(text + '\n\n' + link))


def notify_join(tree, member):
    notify([tree.user_id], 'Новый участник дерева',
           f'Пользователь {member.username} присоединился к дереву «{tree.name}».', tree.id, 'members')


def notify_comment(tree, person, body):
    audience = {tree.user_id, *db.session.scalars(db.select(Comment.user_id).where(
        Comment.person_id == person.id))}
    names = set(re.findall(r'(?<![\w@])@([\w-]+(?:\.[\w-]+)*)', body))
    mentioned = set()
    if names:
        matches = members(tree.id).filter(User.username.in_(names))
        mentioned = {u.id for u in matches if u.id != current_user.id}
    text = f'В дереве «{tree.name}» обсуждают карточку «{person.full_name}».'
    notify(mentioned, 'Вас упомянули в обсуждении', text, tree.id, str(person.id))
    notify(audience - mentioned - {current_user.id}, 'Новый комментарий', text, tree.id, str(person.id))


@mail_bp.route('/mail/event/<int:tree_id>/<event>', methods=['GET', 'POST'])
@login_required
def open_event(tree_id, event):
    tree = next((p.tree for p in available_permissions() if p.tree_id == tree_id), None)
    if not tree:
        abort(403)
    if event in ('members', 'requests'):
        if tree.user_id != current_user.id:
            abort(403)
        target = url_for('access.manage' if event == 'members' else 'person.view_merge_requests')
    elif event.isdecimal() and len(event) <= 10:
        target = url_for('person.person_detail', person_id=int(event), _anchor='discussion')
    else:
        abort(404)
    if get_active_tree().id != tree_id:
        if request.method == 'GET':
            return render_template('open_event.html', tree=tree)
        session['active_tree_id'] = tree_id
    return redirect(target)


def site_admin():
    return current_user.is_authenticated and current_user.id in current_app.config['MAIL_ADMIN_IDS']


@mail_bp.app_context_processor
def mail_context():
    return dict(mail_admin=site_admin())


def recipients(tree, audience):
    if audience == 'site':
        if not site_admin():
            abort(403)
        tree_id = None
    else:
        if not tree or tree.user_id != current_user.id:
            abort(403)
        tree_id = tree.id
    query = subscribers(MailSettings.announcements, tree_id).filter(User.id != current_user.id)
    if audience not in ('site', 'tree'):
        if not audience.isdecimal() or len(audience) > 10:
            abort(400)
        query = query.filter(User.id == int(audience))
    return [user for user in query if valid_email(user.email)]


@mail_bp.route('/mail', methods=['GET', 'POST'])
@login_required
def compose():
    tree = get_active_tree()
    owner = tree and tree.user_id == current_user.id
    if not owner and not site_admin():
        abort(403)
    if request.method == 'POST' and request.form.get('tree_context', type=int) != (tree.id if tree else 0):
        abort(409)
    signing = URLSafeTimedSerializer(current_app.secret_key, salt='mail-preview')
    subject = request.form.get('subject', '').strip()
    body = request.form.get('body', '').strip()
    audience = request.form.get('audience', 'tree' if owner else 'site')
    preview = None
    action = request.form.get('action')
    if request.method == 'POST' and action in ('preview', 'send'):
        users = recipients(tree, audience)
        # Привязываем подтверждение к адресам, не раскрывая их в форме.
        targets = sorted((u.id, u.email) for u in users)
        snapshot = hashlib.sha256(json.dumps([
            current_user.id, tree.id if tree else 0, audience, subject, body, targets
        ]).encode()).hexdigest()
        if not subject or len(subject) > 150 or '\r' in subject or '\n' in subject or not 1 <= len(body) <= 5000:
            flash('Проверьте тему и текст сообщения.', 'warning')
        elif not users:
            flash('Нет подписанных получателей с подтверждённой почтой.', 'warning')
        elif action == 'preview':
            preview = signing.dumps([secrets.token_urlsafe(24), snapshot])
        elif current_app.config['MAIL_SUPPRESS_SEND']:
            flash('Отправка почты отключена.', 'warning')
        else:
            try:
                key, approved = signing.loads(request.form.get('preview', ''), max_age=900)
            except BadSignature:
                abort(400)
            if snapshot != approved:
                flash('Текст или список получателей изменился. Проверьте письмо ещё раз.', 'warning')
            else:
                batch = MailBatch(id=key, sender_id=current_user.id,
                                  tree_id=None if audience == 'site' else tree.id,
                                  subject=subject, total=len(users))
                db.session.add(batch)
                addresses = list(dict.fromkeys(u.email for u in users))
                prefix = 'Администрация сайта' if audience == 'site' else f'{current_user.username} · {tree.name}'
                try:
                    db.session.commit()
                except IntegrityError:
                    db.session.rollback()
                    flash('Это письмо уже обрабатывалось.', 'warning')
                    return redirect(url_for('mailing.compose'))
                batch.accepted = deliver(addresses, subject, with_footer(f'{prefix}\n\n{body}'))
                db.session.commit()
                flash(f'Почтовый сервер принял {batch.accepted} из {batch.total} писем.',
                      'success' if batch.accepted == batch.total else 'warning')
                return redirect(url_for('mailing.compose'))
    elif request.method == 'POST' and action != 'edit':
        abort(400)
    members = recipients(tree, 'tree') if owner else []
    history = MailBatch.query.filter_by(sender_id=current_user.id).order_by(MailBatch.created_at.desc()).limit(10)
    return render_template('mail.html', tree=tree, owner=owner, members=members, history=history,
                           site_count=len(recipients(tree, 'site')) if site_admin() else 0,
                           subject=subject, body=body, audience=audience, preview=preview,
                           chosen=users if preview else [])


@mail_bp.cli.command('test')
@click.argument('address')
def test_mail(address):
    """Отправить диагностическое письмо на один указанный адрес."""
    if current_app.config['MAIL_SUPPRESS_SEND']:
        raise click.ClickException('Отправка отключена. Проверьте MAIL_SUPPRESS_SEND.')
    if not valid_email(address) or not deliver([address], 'Проверка почты', 'Почта сайта «Семейное древо» работает.'):
        raise click.ClickException('Проверьте адрес и настройки SMTP.')
    click.echo('SMTP принял тестовое письмо.')
