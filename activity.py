"""Журнал сохраняется в одной транзакции с действием. Входы не относятся к дереву."""
from datetime import timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, render_template, request
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from helpers import get_active_tree
from models import Activity, User, db

activity_bp = Blueprint('activity', __name__)
KINDS = {'people': 'Карточки и связи', 'access': 'Участники и приглашения',
         'articles': 'Энциклопедия', 'discussion': 'Комментарии и новости',
         'files': 'Семейный архив', 'history': 'Летопись и переезды'}
PERSON_ACTIONS = {'create': 'Создана карточка', 'update': 'Изменена карточка',
                  'delete': 'Карточка в корзине', 'restore': 'Карточка восстановлена',
                  'relationship': 'Изменены семейные связи', 'merge': 'Объединены данные',
                  'undo': 'Отменена правка'}


def log_event(tree_id, kind, action, *, actor=None, person=None):
    db.session.add(Activity(tree_id=tree_id, kind=kind, action=action,
                            user_id=actor if actor is not None else current_user.id, person=person))


def log_person(person, actor, action):
    label = PERSON_ACTIONS[action]
    if person.id:
        label += f' · №{person.id}'
    log_event(person.tree_id, 'people', label, actor=actor, person=person)


@activity_bp.app_template_filter('local_time')
def local_time(stamp):
    zone = ZoneInfo(current_app.config['FAMILY_TIMEZONE'])
    return stamp.replace(tzinfo=timezone.utc).astimezone(zone).strftime('%d.%m.%Y %H:%M')


@activity_bp.get('/profile/logins')
@login_required
def logins():
    events = Activity.query.filter_by(user_id=current_user.id, kind='login', tree_id=None)
    return render_template('activity.html', page=events.order_by(Activity.id.desc()).paginate(per_page=30))


@activity_bp.get('/tree/activity')
@login_required
def index():
    tree = get_active_tree()
    if not tree or tree.user_id != current_user.id:
        abort(403)
    events = Activity.query.filter_by(tree_id=tree.id)
    actors = User.query.filter(User.id.in_(events.with_entities(Activity.user_id))).order_by(User.username)
    actor = request.args.get('actor', type=int)
    kind = request.args.get('kind', '')
    if kind:
        if kind not in KINDS:
            abort(400)
        events = events.filter_by(kind=kind)
    if actor is not None:
        events = events.filter_by(user_id=actor)
    page = events.options(joinedload(Activity.user), joinedload(Activity.person)).order_by(
        Activity.id.desc()).paginate(per_page=30, error_out=False)
    return render_template('activity.html', tree=tree, page=page, kinds=KINDS,
                           kind=kind, actors=actors, actor=actor)
