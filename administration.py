"""Администрирование учётных записей и отдельный контроль деревьев."""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from accounts import account_for, invalidate, send_reset
from backups import folders
from activity import log_event
from helpers import ROLE_NAMES
from admin_tree_inspection import tree_catalog, tree_preview
from mailing import confirmation
from merges import cancel_pending
from models import (FamilySubmission, Account, AdminLog, AuditLog, Invite, Person, Tree, TreePermission,
                    User, db, utc_now)

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def is_admin():
    return current_user.is_authenticated and current_user.id in current_app.config['SITE_ADMIN_IDS']


def can_inspect_trees():
    # Registration or an email string alone is not a grant. A trusted operator
    # must configure the existing numeric administrator id AND the verified
    # current address. A legacy registration confirmation is not enough.
    email = current_app.config['SITE_TREE_INSPECTOR_EMAIL']
    return bool(is_admin() and current_user.is_active and current_user.is_confirmed
                and email and current_user.email == email
                and current_user.account
                and current_user.account.verified_email == email)


@admin_bp.app_context_processor
def admin_context():
    return dict(can_administer=is_admin(), can_inspect_trees=can_inspect_trees())


@admin_bp.after_request
def protect_inspection_response(response):
    if request.endpoint in ('admin.inspect_trees', 'admin.inspect_tree'):
        response.headers['Cache-Control'] = 'private, no-store'
        # Same-origin HTTPS CSRF form submissions still require a Referer.
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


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


def inspection_filter():
    # A name may be personal data: do not place search terms in URLs/logs.
    # POST only selects a view; it never changes the active tree or its roles.
    submitted = request.form if request.method == 'POST' else request.args
    page = max(1, min(submitted.get('page', 1, type=int), 1_000_000))
    search = request.form.get('q', '').strip()[:300] if request.method == 'POST' else ''
    return page, search


@admin_bp.route('/trees', methods=['GET', 'POST'])
def inspect_trees():
    if not can_inspect_trees():
        abort(403)
    page, search = inspection_filter()
    rows, page, pages, total = tree_catalog(page, search)
    if request.method != 'HEAD':
        record('Просмотр каталога деревьев')
    return render_template('admin_trees.html', rows=rows, page=page, pages=pages,
                           total=total, search=search, filter_url=url_for('admin.inspect_trees'))


@admin_bp.route('/trees/<int:tree_id>', methods=['GET', 'POST'])
def inspect_tree(tree_id):
    if not can_inspect_trees():
        abort(403)
    # This id is independent of the normal active-tree session context.
    tree = db.get_or_404(Tree, tree_id)
    page, search = inspection_filter()
    rows, page, pages, total = tree_preview(tree.id, page, search)
    # No names, search terms or family contents in the administrative log.
    if request.method != 'HEAD':
        record(f'Просмотр дерева №{tree_id}')
    return render_template('admin_tree_preview.html', tree=tree, rows=rows, page=page, pages=pages,
                           total=total, search=search, filter_url=url_for('admin.inspect_tree', tree_id=tree_id))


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
