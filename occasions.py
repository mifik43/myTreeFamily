"""Личная карточка, ближайшие даты и ежедневная отправка по подписке."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import click
from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, url_for)
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from access import owned_tree
from family_tools import family_events, marriages_for
from helpers import ROLE_NAMES, get_active_persons, get_active_tree
from mailing import deliver, valid_email, with_footer
from models import Account, Notice, EventDelivery, GreetingText, Identity, Person, Tree, TreePermission, User, db

occasions_bp = Blueprint('occasions', __name__)
PREFERENCES = {
    'greetings': 'Поздравлять меня с днём рождения и годовщиной свадьбы',
    'week': 'Напоминать о днях рождения за неделю',
    'tomorrow': 'Напоминать о днях рождения за день',
    'today': 'Напоминать о днях рождения в день события',
    'anniversaries': 'Напоминать о годовщинах свадьбы в день события',
    'memorials': 'Напоминать о днях памяти в день события',
}
DEFAULTS = {
    'birthday': '{имя}, поздравляем с днём рождения! Желаем здоровья, радости и тепла близких.',
    'anniversary': '{имя}, поздравляем с годовщиной свадьбы! Желаем счастья вашей семье.',
}


def local_day():
    return datetime.now(ZoneInfo(current_app.config['FAMILY_TIMEZONE'])).date()


def living(person):
    return not any((person.death_year, person.death_month, person.death_day, person.death_notes))


def profile_options():
    tree = get_active_tree()
    identity = db.session.get(Identity, (current_user.id, tree.id)) if tree else None
    people = get_active_persons(tree.id).order_by(Person.surname, Person.name) if tree else []
    return dict(identity=identity, candidates=[p for p in people if living(p)], preferences=PREFERENCES)


def clear_link_notices(tree_id, uid):
    Notice.query.filter(Notice.tree_id == tree_id, Notice.user_id == uid,
                        Notice.kind.in_(('photo', 'story'))).delete()


@occasions_bp.post('/profile/person')
@login_required
def link_person():
    tree = get_active_tree()
    if not tree or request.form.get('tree_context', type=int) != tree.id:
        abort(409)
    identity = db.session.get(Identity, (current_user.id, tree.id))
    if request.form.get('action') == 'unlink':
        if identity:
            clear_link_notices(tree.id, current_user.id)
            db.session.delete(identity)
            db.session.commit()
        flash('Привязка снята.', 'success')
    else:
        person = get_active_persons(tree.id).filter_by(id=request.form.get('person_id', type=int)).first_or_404()
        if not living(person):
            abort(400)
        if not identity:
            identity = Identity(user_id=current_user.id, tree_id=tree.id)
            db.session.add(identity)
        elif identity.person_id != person.id:
            clear_link_notices(tree.id, current_user.id)
        identity.person_id = person.id
        try:
            db.session.commit()
            flash('Ваша карточка в дереве сохранена.', 'success')
        except IntegrityError:
            db.session.rollback()
            flash('Эта карточка уже занята. Обратитесь к владельцу дерева.', 'warning')
    return redirect(url_for('auth.profile'))


@occasions_bp.post('/tree/identity/<int:uid>/remove')
@login_required
def remove_link(uid):
    tree = owned_tree()
    clear_link_notices(tree.id, uid)
    Identity.query.filter_by(tree_id=tree.id, user_id=uid).delete()
    db.session.commit()
    return redirect(url_for('access.manage'))


@occasions_bp.route('/tree/greetings', methods=['GET', 'POST'])
@login_required
def templates():
    tree = owned_tree()
    texts = db.session.get(GreetingText, tree.id)
    if request.method == 'POST':
        values = {k: request.form.get(k, '').strip() for k in DEFAULTS}
        if all(0 < len(value) <= 1500 for value in values.values()):
            db.session.merge(GreetingText(tree_id=tree.id, **values))
            db.session.commit()
            flash('Поздравления сохранены.', 'success')
            return redirect(url_for('occasions.templates'))
        flash('Каждый текст должен содержать от 1 до 1500 символов.', 'warning')
        texts = values
    return render_template('greetings.html', tree=tree, texts=texts or DEFAULTS)


def upcoming(people, today, days=7, marriages=None):
    end = today + timedelta(days=days)
    if marriages is None:
        marriages = marriages_for(people)
    events = []
    for year in range(today.year, end.year + 1):
        for event in family_events(people, marriages, year):
            day, label, person, spouse, original = event
            if not today <= day <= end or label == 'Дата рождения':
                continue
            if label != 'День памяти' and (not living(person) or (spouse and not living(spouse))):
                continue
            if spouse and original.year == year:
                continue
            events.append(event)
    return events


def messages(tree, today):
    people = {p.id: p for p in get_active_persons(tree.id)}
    events = upcoming(people, today)
    if not events:
        return
    links = {i.user_id: i.person_id for i in Identity.query.filter_by(tree_id=tree.id)}
    texts = db.session.get(GreetingText, tree.id)
    users = User.query.join(Account).filter(
        User.is_confirmed.is_(True), Account.blocked.is_(False),
        User.tree_permissions.any(db.and_(TreePermission.tree_id == tree.id,
            db.or_(TreePermission.role.in_(ROLE_NAMES),
                   db.and_(TreePermission.role == 'owner', User.id == tree.user_id)))))
    for user in users.all():
        prefs = user.account
        if not prefs or prefs.verified_email != user.email or not valid_email(user.email):
            continue
        me = links.get(user.id)
        for day, label, p, spouse, original in events:
            delta = (day - today).days
            ids = [p.id] + ([spouse.id] if spouse else [])
            if me in ids:
                if delta or not prefs.greetings or label == 'День памяти':
                    continue
                kind = 'anniversary' if spouse else 'birthday'
                subject = 'С годовщиной свадьбы!' if spouse else 'С днём рождения!'
                template = getattr(texts, kind) if texts else DEFAULTS[kind]
                body = template.replace('{имя}', people[me].name)
            else:
                if label == 'День рождения':
                    if not {0: prefs.today, 1: prefs.tomorrow, 7: prefs.week}.get(delta):
                        continue
                elif delta or not (prefs.anniversaries if spouse else prefs.memorials):
                    continue
                subject = label + ' · ' + day.strftime('%d.%m')
                body = f'{label} · {day:%d.%m.%Y}\n{p.full_name}'
                if spouse:
                    body += ' и ' + spouse.full_name
            key = f'{tree.id}/{user.id}/{today}/{day}/{label}/{ids}'
            yield key, user.email, subject, with_footer(body + f'\n\nДерево «{tree.name}»')


@occasions_bp.cli.command('send')
@click.option('--dry-run', is_flag=True, help='Только подсчитать письма.')
def send_events(dry_run):
    """Отправить поздравления и напоминания за сегодняшний день."""
    if not dry_run and current_app.config['MAIL_SUPPRESS_SEND']:
        raise click.ClickException('Отправка почты отключена.')
    today = local_day()
    count = errors = 0
    for tree in Tree.query.all():
        for key, email, subject, body in messages(tree, today):
            if db.session.get(EventDelivery, key):
                continue
            if dry_run:
                count += 1
                continue
            db.session.add(EventDelivery(key=key))
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                continue
            if deliver([email], subject, body):
                count += 1
            else:
                EventDelivery.query.filter_by(key=key).delete()
                db.session.commit()
                errors += 1
    click.echo(f'{today} · {"Запланировано" if dry_run else "Принято SMTP"} · {count}')
    if errors:
        raise click.ClickException(f'Ошибок отправки · {errors}')
