import io
import math
from hashlib import sha256
from itsdangerous import URLSafeTimedSerializer, BadSignature
from sqlalchemy.exc import IntegrityError, DataError
from privacy import visible_note
from hub import dashboard
from quality import completeness, problems
from datetime import date
from family_tools import MONTHS, family_events, kinship, marriages_for
from family_graph import graph_data, hierarchy_data
from gedcom import MAX_GEDCOM_BYTES, dump_tree, plan_tree, preview_tree, load_plan
from flask import (Blueprint, render_template, redirect, url_for, request,
                   abort, session, flash, send_file, current_app, jsonify)
from activity import log_event
from flask_login import login_required, current_user
from models import db, GraphPosition, Person, Marriage, MergeRequest, Tree, TreePermission, GedcomImportReceipt
from access import generate_invite
from occasions import local_day
from helpers import available_permissions, get_active_tree, get_active_persons, ensure_personal_tree, tree_role
from personal_trees import TreeCreationError, create_additional_tree, MAX_OWNED_TREES
from utils import apply_filters
from tree_directory import (DirectoryFilter, FILTER_KEYS, PAGE_SIZE, directory_base, directory_display,
                            directory_page, directory_surnames, masculine_surname)
from merges import duplicate_pairs, related_requests
import openpyxl

main_bp = Blueprint('main', __name__)

# ----------------------------------------------------------------------
# Вспомогательные функции
# ----------------------------------------------------------------------
def checked_directory_args(tree):
    if 'tree_context' in request.args and request.args.getlist('tree_context') != [str(tree.id)]:
        abort(409, 'Дерево изменилось. Откройте нужное дерево заново.')
    if any(len(request.args.get(key, '')) > 200 for key in FILTER_KEYS):
        abort(400, 'Слишком длинное значение фильтра.')
    return DirectoryFilter.from_args(request.args), max(1, min(100000, request.args.get('page', 1, type=int)))


# ----------------------------------------------------------------------
# Основные маршруты
# ----------------------------------------------------------------------
@main_bp.route('/')
def index():
    if current_user.is_authenticated:
        return dashboard()
    return redirect(url_for('auth.login'))


@main_bp.post('/tree/switch')
@login_required
def switch_tree():
    tree_id = request.form.get('tree_id', type=int)
    if not any(p.tree_id == tree_id for p in available_permissions()):
        abort(403)
    session['active_tree_id'] = tree_id
    return redirect(url_for('main.tree_detail'))


@main_bp.post('/tree/personal')
@login_required
def personal_tree():
    if not current_user.is_confirmed:
        abort(403)
    tree = ensure_personal_tree(current_user)
    db.session.commit()
    session['active_tree_id'] = tree.id
    return redirect(url_for('main.tree_detail'))


@main_bp.route('/tree/new', methods=['GET', 'POST'])
@login_required
def new_tree():
    # Deliberately independent of the active tree (which may be shared or
    # absent). Never accept the prospective owner's identity from the form.
    if not current_user.is_confirmed:
        abort(403)
    if request.method in ('GET', 'HEAD'):
        return render_template('new_tree.html', name='', limit=MAX_OWNED_TREES)
    names = request.form.getlist('name')
    if len(names) != 1 or request.form.getlist('confirmed') != ['yes']:
        return render_template('new_tree.html', name='', limit=MAX_OWNED_TREES,
                               error='Введите название и подтвердите создание отдельного дерева.'), 400
    name = names[0]
    try:
        tree_id = create_additional_tree(current_user.id, session.get('_user_id'), name)
        db.session.commit()
    except TreeCreationError as exc:
        db.session.rollback()
        if exc.status == 403:
            abort(403)
        if exc.status == 429:
            return render_template('new_tree.html', name=name[:200], limit=MAX_OWNED_TREES,
                                   error=str(exc)), 429, {'Retry-After': '60'}
        return render_template('new_tree.html', name=name[:200] if exc.status == 409 else '',
                               limit=MAX_OWNED_TREES, error=str(exc)), exc.status
    except (IntegrityError, DataError):
        db.session.rollback()
        return render_template('new_tree.html', name=name[:200], limit=MAX_OWNED_TREES,
                               error='Создание не завершено. Исходные деревья не изменились. Повторите позже.'), 409
    session['active_tree_id'] = tree_id
    flash('Новое личное дерево создано. Здесь пока нет персон; можно импортировать GEDCOM.', 'success')
    return redirect(url_for('main.tree_detail', tree_context=tree_id))


@main_bp.route('/tree')
@login_required
def tree_detail():
    tree = get_active_tree()
    if not tree:
        flash('У вас нет доступа ни к одному дереву.', 'danger')
        return redirect(url_for('auth.login'))

    view = request.args.get('view', 'table')
    if view not in ('table', 'list', 'tree', 'tree_view'):
        view = 'table'
    selected, page = checked_directory_args(tree)
    filters = {k: v for k, v in request.args.items() if v and k in FILTER_KEYS}
    common_params = dict(filters=filters, tree=tree, current_surname=selected.surname,
        search_query=selected.search, ye=selected.ye, birth_year_from=selected.year_from,
        birth_year_to=selected.year_to, birth_city_search=selected.city,
        extra_info_search=selected.note, active_tree=tree)
    if view == 'table':
        rows, count = directory_page(tree.id, selected, page)
        pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
        if page > pages:
            return redirect(url_for('main.tree_detail', view='table', page=pages, tree_context=tree.id, **filters))
        people = [directory_display(row) for row in rows]
        return render_template('tree_detail.html', view='table', persons=people, total=directory_base(tree.id).with_entities(db.func.count(Person.id)).scalar() if filters else count,
            surnames=directory_surnames(tree.id), count=count, directory_page=page, directory_pages=pages,
            page_first=(page - 1) * PAGE_SIZE + 1 if count else 0,
            page_last=min(page * PAGE_SIZE, count), **common_params)

    # Graphs and hierarchical lists need all filtered relationship nodes. Their
    # existing behavior stays unchanged; only the directory is paginated.
    all_persons = get_active_persons(tree_id=tree.id).order_by(Person.surname, Person.name, Person.id).all()
    surnames = sorted({masculine_surname(p.surname) for p in all_persons})
    persons = [p for p in all_persons if masculine_surname(p.surname) == selected.surname] if (
        selected.surname and selected.surname != 'Все') else all_persons
    persons = apply_filters(persons, selected.search, selected.ye, selected.year_from,
                            selected.year_to, selected.city, selected.note)
    common_params.update(total=len(all_persons), persons=persons, surnames=surnames)

    if view == 'tree':
        common_params.update(graph_data(tree, persons, current_user.id, request.args))
        return render_template('tree_detail.html', view='tree', **common_params)

    if view == 'tree_view':
        common_params['hierarchy'] = hierarchy_data(tree, persons)
        return render_template('tree_detail.html', view=view, **common_params)

    if view == 'list':
        # Строим дерево из результатов фильтра, не загружая детей по одному.
        children = {p.id: [] for p in persons}
        roots = []
        for person in persons:
            parent_ids = {person.father_id, person.mother_id} & children.keys()
            if not parent_ids:
                roots.append(person)
            for parent_id in parent_ids:
                children[parent_id].append(person)
        return render_template('tree_detail.html', view=view, root_persons=roots,
                               children=children, **common_params)

    abort(400)


@main_bp.route('/tree/data')
@login_required
def tree_data():
    tree = get_active_tree()
    if not tree:
        return {'error': 'no active tree'}, 403
    filters, page = checked_directory_args(tree)
    rows, total = directory_page(tree.id, filters, page)
    people = [directory_display(row) for row in rows]
    response = jsonify({'persons': [{
        'id': p.id, 'surname': p.surname, 'name': p.name, 'patronymic': p.patronymic or '',
        'birth_display': p.birth_display, 'birth_city': p.birth_city or '', 'full_name': p.full_name,
    } for p in people], 'has_more': page * PAGE_SIZE < total, 'total': total, 'page': page})
    response.cache_control.no_store = True
    response.cache_control.private = True
    return response


main_bp.add_url_rule('/invite/generate', view_func=login_required(generate_invite), methods=['POST'])


# ----------------------------------------------------------------------
# Дубликаты
# ----------------------------------------------------------------------
@main_bp.route('/tree/duplicates')
@login_required
def find_duplicates():
    tree = get_active_tree()
    if not tree:
        flash('Нет активного дерева', 'danger')
        return redirect(url_for('main.tree_detail'))

    if tree.user_id != current_user.id:
        abort(403)
    local, external = duplicate_pairs(tree, include_other_trees=True)
    ids = {source.id for source, _ in external}
    states = {}
    if ids:
        for item in related_requests(ids).filter(MergeRequest.status.in_(['pending', 'accepted'])):
            states[item.source_person_id, item.target_person_id] = item.status
            states[item.target_person_id, item.source_person_id] = item.status
    return render_template('duplicates.html', tree=tree, local=local,
                           external=external, states=states)


# ----------------------------------------------------------------------
# Корзина
# ----------------------------------------------------------------------
@main_bp.route('/trash')
@login_required
def trash():
    tree = get_active_tree()
    if not tree:
        flash('Нет активного дерева', 'danger')
        return redirect(url_for('main.tree_detail'))
    deleted_persons = Person.query.filter(
        Person.tree_id == tree.id,
        Person.deleted_at != None
    ).order_by(Person.deleted_at.desc()).all()
    return render_template('trash.html', tree=tree, deleted_persons=deleted_persons)


# ----------------------------------------------------------------------
# GEDCOM экспорт / импорт
# ----------------------------------------------------------------------
@main_bp.route('/tree/export/gedcom')
@login_required
def export_gedcom():
    tree = get_active_tree()
    if not tree:
        flash('Нет активного дерева', 'danger')
        return redirect(url_for('main.tree_detail'))

    persons = get_active_persons(tree.id).order_by(Person.id).all()
    marriages = Marriage.query.join(Person, Person.id == Marriage.husband_id).filter(
        Person.tree_id == tree.id).all()
    output = io.BytesIO(dump_tree(persons, marriages))
    response = send_file(output, mimetype='text/plain', as_attachment=True,
                         download_name=f'tree_{tree.id}.ged')
    response.cache_control.no_store = True
    response.cache_control.private = True
    return response


def import_signer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt='gedcom-preview-v1')


def import_payload(tree, digest, summary):
    return {'uid': current_user.id, 'tree': tree.id, 'digest': digest, 'summary': summary}


def lock_import_tree(tree):
    # Serialize repeated exact-file commits and re-check the live access grant.
    if db.engine.dialect.name == 'sqlite':
        db.session.execute(db.update(Tree).where(Tree.id == tree.id).values(name=Tree.name))
    else:
        Tree.query.filter_by(id=tree.id).with_for_update().first_or_404()
    if tree.user_id == current_user.id:
        return
    grants = TreePermission.query.filter_by(tree_id=tree.id, user_id=current_user.id).with_for_update().all()
    # Match the existing conservative duplicate-grant policy; ignore legacy invalid grants.
    valid = [g.role for g in grants if g.role in ('viewer', 'contributor', 'author', 'editor')]
    if not valid or any(role != 'editor' for role in valid):
        abort(403)


@main_bp.route('/tree/import/gedcom', methods=['GET', 'POST'])
@login_required
def import_gedcom():
    tree = get_active_tree()
    if not tree or tree_role(tree) not in ('owner', 'editor'):
        abort(403)
    if request.method == 'GET':
        return render_template('import_gedcom.html', tree=tree)
    if request.form.getlist('tree_context') != [str(tree.id)]:
        abort(409, 'Дерево изменилось. Откройте нужное дерево и повторите действие.')
    action = request.form.get('action', 'preview')
    if action not in ('preview', 'confirm'):
        abort(400)
    file = request.files.get('gedcom_file')
    if not file or file.filename == '':
        flash('Файл не выбран', 'danger')
        return render_template('import_gedcom.html', tree=tree), 400
    raw = file.read(MAX_GEDCOM_BYTES + 1)
    if len(raw) > MAX_GEDCOM_BYTES:
        abort(413)
    digest = sha256(raw).hexdigest()
    try:
        plan = plan_tree(raw.decode('utf-8-sig'))
    except (ValueError, KeyError):
        flash('Не удалось прочитать файл. Проверьте формат GEDCOM, допустимый размер и родственные связи.', 'danger')
        return render_template('import_gedcom.html', tree=tree), 400
    if action == 'confirm':
        if request.form.get('confirmed') != 'yes':
            abort(400)
        try:
            payload = import_signer().loads(request.form.get('preview_token', ''), max_age=900)
        except BadSignature:
            abort(409, 'Предпросмотр недействителен или устарел. Повторите проверку файла.')
        if not isinstance(payload, dict) or any(payload.get(k) != v for k, v in
                {'uid': current_user.id, 'tree': tree.id, 'digest': digest}.items()):
            abort(409, 'Файл, дерево или пользователь отличаются от предпросмотра.')
        lock_import_tree(tree)
    receipt = db.session.get(GedcomImportReceipt, (tree.id, digest))
    if receipt:
        flash('Этот точный файл уже был импортирован в выбранное дерево. Повтор не создан.', 'warning')
        return render_template('import_gedcom.html', tree=tree), 409
    summary = preview_tree(plan, tree.id)
    if action == 'preview' or payload.get('summary') != summary:
        if action == 'confirm':
            flash('Данные дерева изменились. Проверьте обновлённый предпросмотр.', 'warning')
            db.session.rollback()
        token = import_signer().dumps(import_payload(tree, digest, summary))
        return render_template('import_gedcom.html', tree=tree, preview=summary, preview_token=token), (409 if action == 'confirm' else 200)
    try:
        db.session.add(GedcomImportReceipt(tree_id=tree.id, digest=digest, person_count=summary['persons']))
        db.session.flush()  # Reserve exact-file identity before writing any family rows.
        count = load_plan(plan, tree.id)
        log_event(tree.id, 'people', f'Импорт GEDCOM · добавлено карточек {count}')
        db.session.commit()
    except (IntegrityError, DataError, ValueError):
        db.session.rollback()
        flash('Импорт не завершён: конфликт данных или повторный файл. Семейные записи не изменены.', 'danger')
        return render_template('import_gedcom.html', tree=tree), 409
    flash(f'Импорт завершён. Добавлено персон — {count}.', 'success')
    return redirect(url_for('main.tree_detail'))


# ----------------------------------------------------------------------
# Экспорт в Excel
# ----------------------------------------------------------------------
@main_bp.route('/tree/export/excel')
@login_required
def export_excel():
    tree = get_active_tree()
    if not tree:
        flash('Нет активного дерева', 'danger')
        return redirect(url_for('main.tree_detail'))

    persons = get_active_persons(tree_id=tree.id).all()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Персоны"
    headers = ['Фамилия', 'Имя', 'Отчество', 'Девичья фамилия', 'Пол',
               'Дата рождения', 'Дата смерти', 'Город рождения', 'Дополнительная информация']
    ws.append(headers)

    for p in persons:
        ws.append([
            p.surname,
            p.name,
            p.patronymic,
            p.maiden_name or '',
            'Мужской' if p.gender == 'M' else 'Женский',
            p.birth_display,
            p.death_display,
            p.birth_city or '',
            visible_note(p) or ''
        ])
    # Строки анкеты и карточки должны оставаться текстом в Excel.
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if cell.data_type == 'f':
                cell.data_type = 's'

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    response = send_file(output,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                         as_attachment=True, download_name=f'tree_{tree.id}_persons.xlsx')
    response.cache_control.no_store = True
    response.cache_control.private = True
    return response


# ----------------------------------------------------------------------
# Карта (Яндекс.Карты)
# ----------------------------------------------------------------------
@main_bp.route('/tree/map')
@login_required
def tree_map():
    from journeys import map_page
    return map_page(*active_people())


def active_people():
    tree = get_active_tree()
    if not tree:
        abort(403)
    people = get_active_persons(tree.id).order_by(Person.surname, Person.name, Person.id)
    return tree, {p.id: p for p in people}


@main_bp.get('/tree/kinship')
@login_required
def kinship_page():
    tree, people = active_people()
    first = request.args.get('first', type=int)
    second = request.args.get('second', type=int)
    if ('first' in request.args and first not in people) or ('second' in request.args and second not in people):
        abort(404)
    result = kinship(people, first, second, tree.id) if first and second else None
    return render_template('kinship.html', tree=tree, people=people, first=first, second=second, result=result)


@main_bp.get('/tree/calendar')
@login_required
def calendar_page():
    tree, people = active_people()
    today = local_day()
    year = request.args.get('year', today.year, type=int)
    month = request.args.get('month', 0, type=int)
    if not 1 <= year <= 9999 or not 0 <= month <= 12:
        abort(400)
    events = family_events(people, marriages_for(people), year)
    if month:
        events = [event for event in events if event[0].month == month]
    return render_template('calendar.html', tree=tree, year=year, month=month,
                           today=today, months=MONTHS, events=events)


@main_bp.get('/tree/export/pdf')
@login_required
def export_pdf():
    from tree_pdf import report
    tree, people = active_people()
    start = request.args.get('start', type=int)
    if 'start' in request.args and start not in people:
        abort(404)
    output = report(tree, people, marriages_for(people), start)
    response = send_file(output, mimetype='application/pdf', as_attachment=True,
                         download_name=f'tree_{tree.id}' + (f'_branch_{start}' if start else '') + '.pdf')
    response.cache_control.no_store = True
    return response


@main_bp.get('/tree/export/backup')
@login_required
def export_backup():
    from access import owned_tree
    from backups import tree_archive
    tree = owned_tree()
    people = {p.id: p for p in get_active_persons(tree.id)}
    archive = tree_archive(tree, people)
    response = send_file(archive, mimetype='application/zip', as_attachment=True,
                         download_name=f'tree_{tree.id}_{date.today()}.zip')
    response.cache_control.no_store = True
    return response


@main_bp.get('/tree/check')
@login_required
def check_tree():
    tree, people = active_people()
    scores = completeness(people)
    ranked = sorted(people.values(), key=lambda p: scores[p.id]['percent'])
    return render_template('quality.html', tree=tree, scores=scores, ranked=ranked,
                           issues=problems(people, marriages_for(people), local_day()))


@main_bp.post('/tree/positions')
@login_required
def save_positions():
    tree = get_active_tree()
    payload = request.get_json()
    if not isinstance(payload, dict) or payload.get('tree') != tree.id:
        abort(409)
    own = GraphPosition.query.filter_by(tree_id=tree.id, user_id=current_user.id)
    if payload.get('reset') is True:
        own.delete()
    else:
        changes = payload.get('positions')
        if not isinstance(changes, list) or not changes:
            abort(400)
        ids = set(db.session.scalars(db.select(Person.id).where(Person.tree_id == tree.id,
                                                                Person.deleted_at.is_(None))))
        existing = {row.person_id: row for row in own}
        for change in changes:
            if not isinstance(change, dict):
                abort(400)
            pid, x, y = (change.get(k) for k in ('id', 'x', 'y'))
            if type(pid) is not int or pid not in ids:
                abort(404)
            if not all(type(v) in (float, int) and abs(v) <= 10000000 and math.isfinite(v) for v in (x, y)):
                abort(400)
            if pid not in existing:
                existing[pid] = GraphPosition(user_id=current_user.id, tree_id=tree.id, person_id=pid)
                db.session.add(existing[pid])
            existing[pid].x, existing[pid].y = x, y
    db.session.commit()
    return {'saved': True}
