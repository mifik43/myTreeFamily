from flask import Blueprint, render_template, redirect, url_for, request, flash, abort
from flask_login import login_required, current_user
from sqlalchemy.exc import OperationalError
import edit_guard
import marriage_guard
from models import db, Person, Marriage, SiblingLink
from utils import event_date, find_duplicates
from merges import log_change
from helpers import get_active_tree, get_active_persons
from family_links import (add_marriage_record, log_marriage, marriage_dates,
                          marriage_description, attach_parent, add_direct_link, second_parent_candidates,
                          second_parent_choice, SecondParentChoiceError)

rel_bp = Blueprint('relationships', __name__)

@rel_bp.route('/marriage/add', methods=['GET', 'POST'])
@login_required
def add_marriage():
    tree = get_active_tree()
    if not tree:
        flash('Нет активного дерева', 'danger')
        return redirect(url_for('main.tree_detail'))
    if request.method == 'POST':
        husband_id = request.form.get('husband_id', type=int)
        wife_id = request.form.get('wife_id', type=int)
        if not husband_id or not wife_id:
            flash('Необходимо выбрать мужа и жену', 'danger')
            return redirect(url_for('relationships.add_marriage'))
        h = db.session.get(Person, husband_id)
        w = db.session.get(Person, wife_id)
        if not h or not w or h.is_deleted or w.is_deleted or h.tree_id != tree.id or w.tree_id != tree.id:
            abort(403)
        if h.gender != 'M' or w.gender != 'F':
            flash('Проверьте выбранных супругов.', 'warning')
            return redirect(url_for('relationships.add_marriage'))
        try:
            marriage = add_marriage_record(h, w, *marriage_dates(request.form))
        except ValueError as error:
            flash(str(error), 'warning')
            return redirect(url_for('relationships.add_marriage'))
        log_marriage(marriage, current_user.id)
        db.session.commit()
        flash('Брак добавлен', 'success')
        return redirect(url_for('main.tree_detail'))
    persons = get_active_persons(tree.id).order_by(Person.surname, Person.name).all()
    return render_template('add_marriage.html', tree=tree, persons=persons)

def child_form(tree, parent, draft=None, choice_error=None):
    return render_template('add_child.html', tree=tree, parent=parent,
                           spouses=second_parent_candidates(parent), child_draft=draft or {},
                           choice_error=choice_error), (409 if choice_error else 200)


@rel_bp.route('/person/<int:person_id>/add_child', methods=['GET', 'POST'])
@login_required
def add_child(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    parent = db.session.get(Person, person_id)
    if not parent or parent.is_deleted or parent.tree_id != tree.id:
        abort(404)

    if request.method == 'POST':
        if request.form.getlist('tree_context') != [str(tree.id)]:
            abort(409, 'Дерево изменилось. Откройте нужное дерево заново.')
        try:
            second_parent = second_parent_choice(parent, request.form)
        except SecondParentChoiceError as error:
            return child_form(tree, parent, request.form, str(error))
        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return child_form(tree, parent, request.form)
        patronymic = request.form.get('patronymic', '').strip() or None
        gender = request.form.get('gender')
        if gender not in ('M', 'F'):
            flash('Некорректный пол', 'danger')
            return child_form(tree, parent, request.form)
        maiden_name = request.form.get('maiden_name', '').strip() or None

        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()
        second_parent_id = second_parent.id if second_parent else None

        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, maiden_name, gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic,
                                   gender=gender, maiden_name=maiden_name,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type='child', parent_id=parent.id,
                                   second_parent_id=second_parent_id,
                                   marriage_date=None)

        child = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, gender=gender,
            maiden_name=maiden_name,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info
        )
        if parent.gender == 'M':
            child.father_id = parent.id
            child.mother_id = second_parent_id
        else:
            child.mother_id = parent.id
            child.father_id = second_parent_id

        db.session.add(child)
        log_change(child, current_user.id, 'create', after=child.full_name)
        db.session.commit()
        flash('Ребёнок добавлен', 'success')
        return redirect(url_for('person.person_detail', person_id=parent.id))

    return child_form(tree, parent)

@rel_bp.route('/person/<int:person_id>/add_spouse', methods=['GET', 'POST'])
@login_required
def add_spouse(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    if not person or person.is_deleted or person.tree_id != tree.id:
        abort(404)
    opposite_gender = 'F' if person.gender == 'M' else 'M'

    if request.method == 'POST':
        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return render_template('add_spouse.html', tree=tree, person=person, opposite_gender=opposite_gender)
        patronymic = request.form.get('patronymic', '').strip() or None
        maiden_name = request.form.get('maiden_name', '').strip() or None
        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()
        marriage_date_str = request.form.get('marriage_date')
        try:
            marriage_date, _ = marriage_dates(request.form)
        except ValueError as error:
            flash(str(error), 'warning')
            return redirect(request.path)

        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, maiden_name, opposite_gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic,
                                   gender=opposite_gender, maiden_name=maiden_name,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type='spouse', parent_id=person.id,
                                   second_parent_id=None,
                                   marriage_date=marriage_date_str)

        spouse = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, gender=opposite_gender,
            maiden_name=maiden_name,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info
        )
        db.session.add(spouse)
        log_change(spouse, current_user.id, 'create', after=spouse.full_name)
        db.session.flush()
        marriage = add_marriage_record(person, spouse, marriage_date)
        log_marriage(marriage, current_user.id)
        db.session.commit()
        flash('Супруг(а) добавлен(а)', 'success')
        return redirect(url_for('person.person_detail', person_id=person.id))

    return render_template('add_spouse.html', tree=tree, person=person, opposite_gender=opposite_gender)

@rel_bp.route('/person/<int:person_id>/add_parent', methods=['GET', 'POST'])
@login_required
def add_parent(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    child = db.session.get(Person, person_id)
    if not child or child.is_deleted or child.tree_id != tree.id:
        abort(404)

    has_father = child.father_id is not None
    has_mother = child.mother_id is not None
    if has_father and has_mother:
        flash('У этой персоны уже указаны оба родителя', 'info')
        return redirect(url_for('person.person_detail', person_id=child.id))

    req_gender = request.args.get('gender')
    if req_gender == 'M' and not has_father:
        missing_gender = 'M'
    elif req_gender == 'F' and not has_mother:
        missing_gender = 'F'
    else:
        missing_gender = 'M' if not has_father else 'F'

    if request.method == 'POST':
        gender = request.form.get('gender')
        if gender not in ('M', 'F'):
            flash('Не указан пол', 'danger')
            return render_template('add_parent.html', tree=tree, person=child, missing_gender=missing_gender)
        if gender == 'M' and child.father_id:
            flash('У персоны уже есть отец', 'danger')
            return render_template('add_parent.html', tree=tree, person=child, missing_gender=missing_gender)
        if gender == 'F' and child.mother_id:
            flash('У персоны уже есть мать', 'danger')
            return render_template('add_parent.html', tree=tree, person=child, missing_gender=missing_gender)

        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return render_template('add_parent.html', tree=tree, person=child, missing_gender=missing_gender)
        patronymic = request.form.get('patronymic', '').strip() or None
        maiden_name = request.form.get('maiden_name', '').strip() or None
        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()

        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, maiden_name, gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic,
                                   gender=gender, maiden_name=maiden_name,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type='parent', parent_id=child.id,
                                   second_parent_id=None, marriage_date=None)

        parent = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, gender=gender,
            maiden_name=maiden_name,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info
        )
        db.session.add(parent)
        log_change(parent, current_user.id, 'create', after=parent.full_name)
        db.session.flush()
        if gender == 'M':
            child.father_id = parent.id
        else:
            child.mother_id = parent.id
        db.session.commit()
        flash('Родитель добавлен', 'success')
        return redirect(url_for('person.person_detail', person_id=child.id))

    return render_template('add_parent.html', tree=tree, person=child, missing_gender=missing_gender)

@rel_bp.route('/person/<int:person_id>/add_sibling', methods=['GET', 'POST'])
@login_required
def add_sibling(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    if not person or person.is_deleted or person.tree_id != tree.id:
        abort(404)

    if request.method == 'POST':
        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return render_template('add_sibling.html', tree=tree, person=person)
        patronymic = request.form.get('patronymic', '').strip() or None
        maiden_name = request.form.get('maiden_name', '').strip() or None
        gender = request.form.get('gender')
        if gender not in ('M', 'F'):
            flash('Некорректный пол', 'danger')
            return render_template('add_sibling.html', tree=tree, person=person)
        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()

        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, maiden_name, gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic,
                                   gender=gender, maiden_name=maiden_name,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type='sibling', parent_id=person.id,
                                   second_parent_id=None, marriage_date=None)

        sibling = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, gender=gender,
            maiden_name=maiden_name,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info
        )
        if person.father or person.mother:
            sibling.father_id = person.father_id
            sibling.mother_id = person.mother_id
        else:
            db.session.add(sibling)
            log_change(sibling, current_user.id, 'create', after=sibling.full_name)
            db.session.flush()
            pid1, pid2 = sorted([person.id, sibling.id])
            link = SiblingLink(person1_id=pid1, person2_id=pid2, tree_id=tree.id)
            db.session.add(link)
            db.session.commit()
            flash(f'{"Брат" if gender == "M" else "Сестра"} добавлен(а) как предполагаемый родственник', 'success')
            return redirect(url_for('person.person_detail', person_id=person.id))

        db.session.add(sibling)
        log_change(sibling, current_user.id, 'create', after=sibling.full_name)
        db.session.commit()
        flash('Брат/сестра добавлен(а)', 'success')
        return redirect(url_for('person.person_detail', person_id=person.id))

    return render_template('add_sibling.html', tree=tree, person=person)

@rel_bp.route('/person/<int:person_id>/add_step_parent', methods=['GET', 'POST'])
@login_required
def add_step_parent(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    if not person or person.is_deleted or person.tree_id != tree.id:
        abort(404)

    if request.method == 'POST':
        parent_id = request.form.get('parent_id', type=int)
        if not parent_id:
            flash('Необходимо выбрать родителя', 'danger')
            return redirect(url_for('relationships.add_step_parent', person_id=person.id))
        parent = db.session.get(Person, parent_id)
        if not parent or parent.is_deleted or parent.tree_id != tree.id or parent.id not in [person.father_id, person.mother_id]:
            abort(403)

        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return render_template('add_step_parent.html', tree=tree, person=person)
        gender = 'F' if parent.gender == 'M' else 'M'
        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()
        marriage_date_str = request.form.get('marriage_date')
        try:
            marriage_date, _ = marriage_dates(request.form)
        except ValueError as error:
            flash(str(error), 'warning')
            return redirect(request.path)

        patronymic = request.form.get('patronymic', '').strip() or None
        maiden_name = request.form.get('maiden_name', '').strip() or None
        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, maiden_name, gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic, maiden_name=maiden_name,
                                   gender=gender,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type='step_parent', parent_id=parent.id,
                                   second_parent_id=None, marriage_date=marriage_date_str,
                                   original_person_id=person.id)

        spouse = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, maiden_name=maiden_name, gender=gender,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info
        )
        db.session.add(spouse)
        log_change(spouse, current_user.id, 'create', after=spouse.full_name)
        db.session.flush()
        marriage = add_marriage_record(parent, spouse, marriage_date)
        log_marriage(marriage, current_user.id)
        db.session.commit()
        flash('Приёмный родитель добавлен через брак', 'success')
        return redirect(url_for('person.person_detail', person_id=person.id))

    available_parents = [p for p in (person.father, person.mother) if person.visible_relative(p)]
    return render_template('add_step_parent.html', tree=tree, person=person, available_parents=available_parents)

@rel_bp.route('/person/<int:person_id>/add_godparent', methods=['GET', 'POST'])
@login_required
def add_godparent(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    if not person or person.is_deleted or person.tree_id != tree.id:
        abort(404)

    if request.method == 'POST':
        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return render_template('add_godparent.html', tree=tree, person=person)
        patronymic = request.form.get('patronymic', '').strip() or None
        gender = request.form.get('gender')
        if gender not in ('M', 'F'):
            flash('Некорректный пол', 'danger')
            return render_template('add_godparent.html', tree=tree, person=person)
        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()

        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, gender=gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic,
                                   gender=gender,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type='godparent', parent_id=person.id,
                                   second_parent_id=None, marriage_date=None)

        godparent = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, gender=gender,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info
        )
        db.session.add(godparent)
        log_change(godparent, current_user.id, 'create', after=godparent.full_name)
        db.session.flush()
        pid1, pid2 = sorted([person.id, godparent.id])
        link = SiblingLink(person1_id=pid1, person2_id=pid2, tree_id=tree.id,
                           relation_type='godparent')
        db.session.add(link)
        db.session.commit()
        flash('Крёстный/крёстная добавлен(а)', 'success')
        return redirect(url_for('person.person_detail', person_id=person.id))

    return render_template('add_godparent.html', tree=tree, person=person)

@rel_bp.route('/person/<int:person_id>/remove_parent/<int:parent_id>', methods=['POST'])
@login_required
def remove_parent(person_id, parent_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    parent = db.session.get(Person, parent_id)
    if not person or not parent or person.tree_id != tree.id or parent.tree_id != tree.id:
        abort(404)

    if not person.visible_relative(parent) or person.is_deleted:
        abort(404)
    if person.father_id == parent.id:
        person.father_id = None
    elif person.mother_id == parent.id:
        person.mother_id = None
    else:
        abort(404)
    log_change(person, current_user.id, 'relationship', before='Родитель · ' + parent.full_name)
    db.session.commit()
    flash('Родитель откреплён.', 'success')
    return redirect(url_for('person.person_detail', person_id=person.id))

@rel_bp.route('/person/<int:person_id>/remove_sibling/<int:sibling_id>', methods=['POST'])
@login_required
def remove_sibling(person_id, sibling_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    sibling = db.session.get(Person, sibling_id)
    if not person or not sibling or person.is_deleted or sibling.is_deleted or person.tree_id != tree.id or sibling.tree_id != tree.id:
        abort(404)

    pid1, pid2 = sorted([person.id, sibling.id])
    link = SiblingLink.query.filter_by(person1_id=pid1, person2_id=pid2, tree_id=tree.id).first()
    if link:
        log_change(person, current_user.id, 'relationship', before=sibling.full_name)
        log_change(sibling, current_user.id, 'relationship', before=person.full_name)
        db.session.delete(link)
        db.session.commit()
        flash('Связь удалена', 'success')
    else:
        flash('Явная связь не найдена', 'warning')
    return redirect(url_for('person.person_detail', person_id=person.id))


@rel_bp.post('/person/<int:person_id>/link')
@login_required
def link_existing(person_id):
    tree = get_active_tree()
    people = get_active_persons(tree.id)
    person = people.filter_by(id=person_id).first_or_404()
    other = people.filter_by(id=request.form.get('relative_id', type=int)).first_or_404()
    kind = request.form.get('kind')
    labels = {'parent': ('Родитель', 'Ребёнок'), 'child': ('Ребёнок', 'Родитель'),
              'sibling': ('Брат или сестра', 'Брат или сестра'),
              'godparent': ('Крёстное родство', 'Крёстное родство')}
    try:
        if kind == 'spouse':
            marriage = add_marriage_record(person, other, *marriage_dates(request.form))
            log_marriage(marriage, current_user.id)
        else:
            if kind == 'parent':
                attach_parent(person, other)
            elif kind == 'child':
                attach_parent(other, person)
            elif kind in ('sibling', 'godparent'):
                add_direct_link(person, other, kind)
            else:
                abort(400)
            label, inverse = labels[kind]
            log_change(person, current_user.id, 'relationship', after=f'{label} · {other.full_name}')
            log_change(other, current_user.id, 'relationship', after=f'{inverse} · {person.full_name}')
        db.session.commit()
        flash('Связь добавлена.', 'success')
    except ValueError as error:
        db.session.rollback()
        flash(str(error), 'warning')
    return redirect(url_for('person.person_detail', person_id=person_id))


@rel_bp.post('/person/<int:person_id>/marriage/<int:marriage_id>')
@login_required
def change_marriage(person_id, marriage_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    if request.form.getlist('tree_context') != [str(tree.id)]:
        abort(409, 'Дерево изменилось. Откройте нужное дерево заново.')
    action = request.form.get('action')
    if action not in ('save', 'delete'):
        abort(400)
    try:
        marriage = marriage_guard.lock_marriage(tree, person_id, marriage_id)
        person = get_active_persons(tree.id).filter_by(id=person_id).first_or_404()
        role = edit_guard.live_role(tree, person)
        if role not in ('owner', 'editor'):
            abort(403)
        if not marriage_guard.valid(marriage, tree, role):
            response = render_template('marriage_conflict.html', tree=tree, person_id=person_id, marriage=marriage,
                                       action=action, wedding=request.form.get('marriage_date','')[:10],
                                       divorce=request.form.get('divorce_date','')[:10])
            db.session.rollback()
            return response, 409
        before = marriage_description(marriage)
        if action == 'delete':
            log_marriage(marriage, current_user.id, before, deleted=True)
            db.session.delete(marriage)
        else:
            try:
                marriage.marriage_date, marriage.divorce_date = marriage_dates(request.form)
            except ValueError as error:
                db.session.rollback()
                flash(str(error), 'warning')
                return redirect(url_for('person.person_detail', person_id=person_id))
            log_marriage(marriage, current_user.id, before)
        db.session.commit()
    except OperationalError as error:
        db.session.rollback()
        if edit_guard.lock_conflict(error):
            abort(409, 'Запись о браке занята. Изменения не сохранены. Повторите после обновления.')
        raise
    flash('Запись о браке удалена. Связи с детьми сохранены.' if action == 'delete' else 'Даты брака обновлены.', 'success')
    return redirect(url_for('person.person_detail', person_id=person_id))
