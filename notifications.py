"""Лента событий доступных деревьев, независимая от почтовых подписок."""
from flask import Blueprint, abort, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from helpers import ROLE_NAMES, available_permissions
from models import Identity, Notice, Person, TreePermission, User, db, utc_now

notices_bp = Blueprint('notices', __name__, url_prefix='/notifications')


def members(tree_id):
    return User.query.filter(
        User.is_confirmed.is_(True), ~User.account.has(blocked=True),
        User.tree_permissions.any(db.and_(TreePermission.tree_id == tree_id,
                                           TreePermission.role.in_([*ROLE_NAMES, 'owner']))))


def publish(ids, subject, body, tree_id, event):
    recipients = members(tree_id).filter(User.id.in_(ids)).all()
    for user in recipients:
        db.session.add(Notice(user_id=user.id, tree_id=tree_id,
                              kind='discussion' if event.isdecimal() else event,
                              person_id=int(event) if event.isdecimal() else None,
                              subject=subject, body=body))
    if recipients:
        db.session.commit()


def notify_linked(tree, person_ids, *, photo_id=None, story_id=None):
    """Добавить оповещение в транзакцию создания отметки или истории."""
    if not person_ids:
        return
    links = Identity.query.filter(Identity.tree_id == tree.id, Identity.person_id.in_(person_ids),
                                  Identity.user_id != current_user.id)
    for link in links:
        if link.user.is_active and link.user.is_confirmed:
            db.session.add(Notice(user_id=link.user_id, tree_id=tree.id, person_id=link.person_id,
                                  kind='photo' if photo_id else 'story', photo_id=photo_id, story_id=story_id,
                                  subject='Вас отметили на снимке' if photo_id else 'Вас добавили в семейную историю',
                                  body=''))


def inbox():
    permissions = available_permissions()
    owned = {p.tree_id for p in permissions if p.tree.user_id == current_user.id}
    allowed = {p.tree_id for p in permissions}
    return Notice.query.filter(Notice.user_id == current_user.id, db.or_(
        db.and_(Notice.kind.in_(('members', 'requests', 'submissions')), Notice.tree_id.in_(owned)),
        db.and_(Notice.kind.in_(('discussion', 'photo', 'story', 'decision')), Notice.tree_id.in_(allowed),
                Notice.person.has(db.and_(Person.tree_id == Notice.tree_id, Person.deleted_at.is_(None))))))


@notices_bp.app_context_processor
def badge():
    if not current_user.is_authenticated:
        return {}
    return {'unread_count': inbox().filter_by(read_at=None).count()}


@notices_bp.get('')
@login_required
def index():
    unread = request.args.get('filter') == 'unread'
    query = inbox().options(joinedload(Notice.tree), joinedload(Notice.person))
    if unread:
        query = query.filter_by(read_at=None)
    page = query.order_by(Notice.id.desc()).paginate(per_page=25, error_out=False)
    return render_template('notifications.html', page=page, unread=unread)


@notices_bp.post('/read')
@login_required
def read():
    action = request.form.get('action')
    if action == 'all':
        inbox().filter_by(read_at=None).update({'read_at': utc_now()}, synchronize_session=False)
    elif action in ('open', 'read', 'unread'):
        item = inbox().filter_by(id=request.form.get('id', type=int)).first_or_404()
        item.read_at = None if action == 'unread' else utc_now()
    else:
        abort(400)
    db.session.commit()
    if action == 'open':
        if item.kind in ('submissions', 'decision'):
            session['active_tree_id'] = item.tree_id
            if item.kind == 'decision':
                return redirect(url_for('person.person_detail', person_id=item.person_id))
            return redirect(url_for('forms.index'))
        if item.kind in ('photo', 'story'):
            session['active_tree_id'] = item.tree_id
            if item.photo_id:
                return redirect(url_for('gallery.detail', photo_id=item.photo_id))
            return redirect(url_for('heritage.timeline', _anchor=f'story-{item.story_id}'))
        return redirect(url_for('mailing.open_event', tree_id=item.tree_id,
                                event=str(item.person_id) if item.person_id else item.kind))
    return redirect(url_for('notices.index', filter='unread' if request.form.get('unread') else None))
