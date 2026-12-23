"""Администрирование учётных записей без доступа к содержимому деревьев."""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from accounts import account_for, invalidate, send_reset
from backups import folders
from activity import log_event
from helpers import ROLE_NAMES
from mailing import confirmation
from merges import cancel_pending
from models import (FamilySubmission, Account, AdminLog, AuditLog, Invite, Person, Tree, TreePermission,
                    User, db, utc_now)

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def is_admin():
    return current_user.is_authenticated and current_user.id in current_app.config['SITE_ADMIN_IDS']


@admin_bp.app_context_processor
def admin_context():
    return dict(can_administer=is_admin())


@admin_bp.before_request
@login_required
def restrict():
    if not is_admin():
        abort(403)


def space(folder):
    if not folder.is_dir():
        return 0
    return sum(path.stat().st_size for path in folder.iterdir()
               if path.is_file() and not path.is_symlink())


@admin_bp.get('')
def dashboard():
    search = request.args.get('q', '').strip()
    users = User.query.order_by(User.username).all()
    results = [u for u in users if search.casefold() in ' '.join(filter(None, (
        u.username, u.surname, u.name, u.patronymic, u.maiden_name, u.email))).casefold()]
    usage = {name: space(folder) for name, folder in folders().items()}
    stats = {'Пользователи': len(users),
             'Активны за 30 дней': Account.query.filter(
                 Account.last_seen >= utc_now() - timedelta(days=30)).count(),
             'Деревья': Tree.query.count(),
             'Персоны': Person.query.filter_by(deleted_at=None).count(),
             'Фото': sum(v for k, v in usage.items() if k.endswith('/uploads')),
             'Документы': usage['instance/documents'],
             'Аудио': usage['instance/audio']}
    actions = AuditLog.query.order_by(AuditLog.timestamp.desc()).limit(12).all()
    logs = AdminLog.query.order_by(AdminLog.id.desc()).limit(30).all()
    return render_template('admin.html', users=results, search=search, stats=stats,
                           logs=logs, actions=actions)


@admin_bp.get('/users/<int:uid>')
def details(uid):
    user = db.get_or_404(User, uid)
    trees = Tree.query.filter_by(user_id=uid).order_by(Tree.name).all()
    return render_template('admin_user.html', user=user, trees=trees)


def record(action):
    db.session.add(AdminLog(actor_id=current_user.id, action=action))
    db.session.commit()


@admin_bp.post('/users/<int:uid>')
def manage(uid):
    user = db.get_or_404(User, uid)
    action = request.form.get('action')
    if action in ('block', 'unblock'):
        if uid in current_app.config['SITE_ADMIN_IDS']:
            abort(403)
        account_for(user).blocked = action == 'block'
        invalidate(user)
        label = 'Аккаунт заблокирован' if action == 'block' else 'Блокировка снята'
    elif action in ('reset', 'confirm'):
        if not user.is_active:
            abort(403)
        if action == 'reset':
            sent = send_reset(user)
            label = 'Восстановление пароля'
        else:
            if user.is_confirmed or not user.confirmation_token:
                abort(409)
            sent = confirmation(user)
            label = 'Подтверждение регистрации'
        label += ' · письмо отправлено' if sent else ' · письмо не отправлено, проверьте адрес и интервал отправки'
    else:
        abort(400)
    record(f'{label} · №{uid}')
    flash(label, 'info')
    return redirect(url_for('admin.details', uid=uid))


@admin_bp.post('/users/<int:uid>/transfer/<int:tree_id>')
def transfer(uid, tree_id):
    tree = Tree.query.filter_by(id=tree_id, user_id=uid).with_for_update().first_or_404()
    target = User.query.filter_by(username=request.form.get('username', '').strip()).first()
    members = TreePermission.query.filter_by(tree_id=tree.id)
    if (not target or target.id == uid or not target.is_confirmed or not target.is_active
            or not members.filter_by(user_id=target.id).filter(TreePermission.role.in_(ROLE_NAMES)).first()):
        flash('Укажите логин другого активного участника с подтверждённым аккаунтом.', 'warning')
        return redirect(url_for('admin.details', uid=uid))
    if request.form.get('confirm') != 'yes':
        abort(400)
    if Tree.query.filter_by(id=tree_id, user_id=uid).update(dict(user_id=target.id)) != 1:
        abort(409)
    members.filter_by(user_id=uid).update(dict(role='editor'))
    members.filter_by(user_id=target.id).update(dict(role='owner'))
    Invite.query.filter_by(tree_id=tree_id).delete()
    FamilySubmission.cancel(FamilySubmission.tree_id == tree_id)
    cancel_pending(list(db.session.scalars(db.select(Person.id).filter_by(tree_id=tree_id))))
    log_event(tree_id, 'access', f'Владелец изменён с №{uid} на №{target.id}')
    record(f'Дерево №{tree_id} передано от №{uid} пользователю №{target.id}')
    flash('Владелец изменён.', 'success')
    return redirect(url_for('admin.details', uid=uid))
