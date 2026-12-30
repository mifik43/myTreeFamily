"""Права на дерево, управление участниками и одноразовые приглашения."""
import secrets

from flask import (Blueprint, abort, flash, redirect, render_template, request, session,
                   url_for)
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from helpers import get_active_tree, ROLE_NAMES, tree_role, available_permissions
from mailing import notify_join
from activity import log_event
from privacy import can_view, GROUPS, revoke_access, set_policy
from models import FamilySubmission, CardPrivacy, User, Favorite, GraphPosition, Notice, Identity, AuditLog, Invite, Person, TreePermission, db

access_bp = Blueprint('access', __name__)

# Для ограниченных ролей новые обработчики по умолчанию закрыты.
READ_ONLY = {
    'hub.news', 'hub.compare', 'library.index', 'library.article', 'library.favorites', 'search.index',
    'main.index', 'main.tree_detail', 'main.tree_data', 'main.tree_map',
    'memories.index', 'memories.file',
    'gallery.index', 'gallery.detail', 'gallery.preview',
    'heritage.timeline', 'heritage.statistics',
    'main.kinship_page', 'main.calendar_page', 'main.check_tree',
    'person.person_detail', 'person.show_photo', 'person.person_history',
}


# The exchange dialog and PDF links describe a specific tree. A stale
# tab must not silently export another family after a switch elsewhere.
EXCHANGE_GET = {
    'main.import_gedcom', 'main.export_gedcom', 'main.export_excel',
    'main.export_pdf', 'main.export_backup', 'heritage.book',
}


def authored_ids(tree):
    return set(db.session.scalars(db.select(AuditLog.person_id).join(Person).filter(
        Person.tree_id == tree.id, AuditLog.user_id == current_user.id,
        AuditLog.action == 'create'
    )))


def check_access():
    if not current_user.is_authenticated or request.blueprint not in (
        'main', 'relationships', 'person', 'confirm', 'gallery', 'heritage', 'journeys', 'memories', 'hub', 'library', 'search'
    ):
        return
    if request.endpoint in ('main.index', 'main.switch_tree', 'main.personal_tree', 'main.new_tree'):
        return
    previous = session.get('active_tree_id')
    tree = get_active_tree()
    if not tree and request.endpoint == 'main.tree_detail':
        return render_template('no_access.html'), 403
    if not tree or (request.method == 'POST' and previous and previous != tree.id):
        abort(403)
    if request.method == 'POST' and ('tree_context' in request.form or request.blueprint in ('gallery', 'heritage', 'journeys', 'memories', 'hub', 'library', 'search')):
        if request.form.get('tree_context', type=int) != tree.id:
            abort(409, 'Дерево изменилось. Откройте нужное дерево и повторите действие.')
    role = tree_role(tree)
    if (request.method in ('GET', 'HEAD') and request.endpoint in EXCHANGE_GET
            and role in ('owner', 'editor')
            and (request.endpoint != 'main.export_backup' or role == 'owner')
            and 'tree_context' in request.args
            and request.args.getlist('tree_context') != [str(tree.id)]):
        # Do not switch on a GET or reveal information about the old tree.
        # Legacy context-free URLs retain their original role checks.
        return render_template('exchange_context_conflict.html', tree=tree), 409
    if role in ('owner', 'editor') or request.endpoint in ('main.save_positions', 'library.favorite', 'search.open_result'):
        return
    if request.method in ('GET', 'HEAD') and request.endpoint in READ_ONLY:
        return
    if role in ('contributor', 'author'):
        if request.endpoint in ('person.add_person', 'person.add_comment', 'person.delete_comment'):
            return
        if request.endpoint == 'confirm.confirm_person' and not request.form.get('person_type'):
            return
        if role == 'author' and request.endpoint in ('person.edit_person', 'person.delete_photo'):
            if request.view_args['person_id'] in authored_ids(tree):
                return
    abort(403)


@access_bp.app_context_processor
def access_context():
    if not current_user.is_authenticated:
        return {'role_names': ROLE_NAMES}
    tree = get_active_tree()
    role = tree_role(tree)
    full = role in ('owner', 'editor')
    mine = authored_ids(tree) if role == 'author' else set()
    return dict(role_names=ROLE_NAMES, role=role, full_access=full, can_view=can_view,
                permissions=available_permissions(), may_add=full or role in ('contributor', 'author'),
                may_edit=lambda person: full or person.id in mine)


def owned_tree():
    tree = get_active_tree()
    if not tree or tree.user_id != current_user.id:
        abort(403)
    if request.method == 'POST' and request.form.get('tree_context', type=int) != tree.id:
        abort(409)
    return tree


@access_bp.get('/tree/access')
@login_required
def manage():
    tree = owned_tree()
    members = TreePermission.query.filter_by(tree_id=tree.id).filter(
        TreePermission.user_id != current_user.id
    ).options(joinedload(TreePermission.user)).order_by(TreePermission.id).all()
    invites = Invite.query.filter_by(tree_id=tree.id).order_by(Invite.created_at.desc()).all()
    return render_template('access.html', tree=tree, members=members, invites=invites,
                           links={i.user_id: i.person for i in Identity.query.filter_by(tree_id=tree.id)})


def generate_invite():
    tree = owned_tree()
    role = request.form.get('role', 'viewer')
    if role not in ROLE_NAMES:
        abort(400)
    log_event(tree.id, 'access', 'Создано приглашение · ' + ROLE_NAMES[role])
    db.session.add(Invite(token=secrets.token_urlsafe(24), tree_id=tree.id, role=role))
    db.session.commit()
    flash('Одноразовая ссылка создана. Передайте её приглашённому участнику.', 'success')
    return redirect(url_for('access.manage'))


@access_bp.post('/tree/access/invite/<int:invite_id>/revoke')
@login_required
def revoke_invite(invite_id):
    tree = owned_tree()
    invite = Invite.query.filter_by(id=invite_id, tree_id=tree.id,
                                    token=request.form.get('token')).first_or_404()
    log_event(tree.id, 'access', 'Приглашение отозвано')
    db.session.delete(invite)
    db.session.commit()
    flash('Ссылка отозвана.', 'success')
    return redirect(url_for('access.manage'))


@access_bp.post('/tree/access/member/<int:permission_id>')
@login_required
def change_member(permission_id):
    tree = owned_tree()
    permission = TreePermission.query.filter_by(id=permission_id, tree_id=tree.id).first_or_404()
    if permission.user_id == tree.user_id or not permission.user:
        abort(403)
    role = request.form.get('role')
    members = TreePermission.query.filter_by(tree_id=tree.id, user_id=permission.user_id)
    if request.form.get('action') == 'revoke':
        log_event(tree.id, 'access', f'Закрыт доступ · {permission.user.username}')
        Favorite.query.filter_by(tree_id=tree.id, user_id=permission.user_id).delete()
        Notice.query.filter_by(tree_id=tree.id, user_id=permission.user_id).delete()
        GraphPosition.query.filter_by(tree_id=tree.id, user_id=permission.user_id).delete()
        Identity.query.filter_by(tree_id=tree.id, user_id=permission.user_id).delete()
        revoke_access(tree.id, permission.user_id)
        FamilySubmission.cancel((FamilySubmission.tree_id == tree.id) &
                                (FamilySubmission.author_id == permission.user_id))
        members.delete()
        flash('Доступ участника отозван.', 'success')
    elif role in ROLE_NAMES:
        log_event(tree.id, 'access', f'Права участника {permission.user.username} · {ROLE_NAMES[role]}')
        members.update({'role': role})
        flash('Права участника обновлены.', 'success')
    else:
        abort(400)
    db.session.commit()
    return redirect(url_for('access.manage'))


def consume_invite(invite, user_id):
    if invite.role not in ROLE_NAMES or invite.tree.user_id == user_id:
        abort(403)
    if TreePermission.query.filter_by(tree_id=invite.tree_id, user_id=user_id).first():
        abort(409, 'У вас уже есть доступ к этому дереву.')
    # Один и тот же токен не может выдать доступ двум пользователям.
    if Invite.query.filter_by(id=invite.id, token=invite.token).delete(synchronize_session=False) != 1:
        abort(410)
    log_event(invite.tree_id, 'access', 'Принято приглашение · ' + ROLE_NAMES[invite.role], actor=user_id)
    db.session.add(TreePermission(user_id=user_id, tree_id=invite.tree_id, role=invite.role))


@access_bp.route('/invite/<token>', methods=['GET', 'POST'])
def accept_invite(token):
    invite = Invite.query.filter_by(token=token).first()
    if not invite or invite.role not in ROLE_NAMES:
        return render_template('invite.html', invite=None), 410
    member = current_user.is_authenticated and TreePermission.query.filter_by(
        tree_id=invite.tree_id, user_id=current_user.id).first()
    if request.method == 'POST':
        if not current_user.is_authenticated:
            abort(403)
        if not member:
            consume_invite(invite, current_user.id)
            tree = invite.tree
            tree_id = tree.id
            db.session.commit()
            notify_join(tree, current_user)
        else:
            tree_id = member.tree_id
        session['active_tree_id'] = tree_id
        return redirect(url_for('main.tree_detail'))
    return render_template('invite.html', invite=invite, member=member)


@access_bp.route('/person/<int:person_id>/privacy', methods=['GET', 'POST'])
@login_required
def privacy(person_id):
    tree = owned_tree()
    query = Person.query.filter_by(tree_id=tree.id, id=person_id, deleted_at=None)
    person = (query.with_for_update() if request.method == 'POST' else query).first_or_404()
    members = User.query.join(TreePermission).filter(
        TreePermission.tree_id == tree.id, TreePermission.role.in_(ROLE_NAMES),
        User.id != tree.user_id).order_by(User.username).all()
    if request.method == 'POST':
        audiences = {}
        allowed = {str(user.id) for user in members}
        for group in GROUPS:
            mode = request.form.get(group)
            if mode not in ('all', 'selected', 'owner'):
                abort(400)
            if mode == 'selected':
                selected = set(request.form.getlist(group + '_users'))
                if not selected <= allowed:
                    abort(400)
                audiences[group] = sorted(map(int, selected))
            elif mode == 'owner':
                audiences[group] = []
        set_policy(person.id, audiences)
        log_event(tree.id, 'access', 'Изменена приватность карточки', person=person)
        db.session.commit()
        flash('Видимость полей сохранена.', 'success')
        return redirect(url_for('person.person_detail', person_id=person.id))
    policy = db.session.get(CardPrivacy, person.id)
    return render_template('privacy.html', tree=tree, person=person, groups=GROUPS, members=members,
                           audiences=policy.audiences if policy else {})
