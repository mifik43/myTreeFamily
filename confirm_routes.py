from flask import Blueprint, redirect, url_for, request, flash, abort
from flask_login import login_required, current_user

from models import db, Person
from helpers import get_active_tree, get_active_persons
from merges import log_change
from family_links import (add_marriage_record, log_marriage, marriage_dates,
                          attach_parent, add_direct_link, check_pair)
from person_routes import save_photos

confirm_bp = Blueprint('confirm', __name__)


def attach_relative(person, relative, kind, people):
    if person == relative:
        raise ValueError('Нельзя связать персону с самой собой.')
    if kind == 'parent':
        attach_parent(relative, person)
    elif kind == 'child':
        attach_parent(person, relative)
        if request.form.get('second_parent_id'):
            other = people.filter_by(id=request.form.get('second_parent_id', type=int)).first_or_404()
            attach_parent(person, other)
    elif kind in ('spouse', 'step_parent'):
        marriage = add_marriage_record(person, relative, *marriage_dates(request.form))
        log_marriage(marriage, current_user.id)
        return
    elif kind == 'sibling' and any(relative.visible_relative(p) for p in (relative.father, relative.mother)):
        check_pair(person, relative)
        for parent in (relative.father, relative.mother):
            if relative.visible_relative(parent):
                attach_parent(person, parent)
    elif kind in ('sibling', 'godparent'):
        add_direct_link(person, relative, kind)
    else:
        abort(400)
    log_change(person, current_user.id, 'relationship', after=relative.full_name)
    log_change(relative, current_user.id, 'relationship', after=person.full_name)


@confirm_bp.post('/confirm_person')
@login_required
def confirm_person():
    tree = get_active_tree()
    if not tree:
        abort(403)
    action = request.form.get('action')
    if action in ('cancel', 'skip'):
        return redirect(url_for('main.tree_detail'))

    people = get_active_persons(tree.id)
    if action == 'use_existing':
        person = people.filter_by(id=request.form.get('existing_person_id', type=int)).first_or_404()
    elif action == 'confirm':
        fields = {key: request.form.get(key, '').strip() or None for key in (
            'surname', 'name', 'gender', 'patronymic', 'maiden_name', 'birth_notes',
            'death_notes', 'birth_city', 'extra_info', 'social_ok', 'social_vk',
            'social_mail', 'social_telegram'
        )}
        if not fields['surname'] or not fields['name'] or fields['gender'] not in ('M', 'F'):
            abort(400)
        for event in ('birth', 'death'):
            for part in ('year', 'month', 'day'):
                key = f'{event}_{part}'
                fields[key] = request.form.get(key, type=int)
        person = Person(tree_id=tree.id, **fields)
        db.session.add(person)
        db.session.flush()
        log_change(person, current_user.id, 'create', after=person.full_name)
    else:
        abort(400)

    destination = person.id
    kind = request.form.get('person_type')
    if kind:
        relative = people.filter_by(id=request.form.get('parent_id', type=int)).first_or_404()
        try:
            attach_relative(person, relative, kind, people)
        except ValueError as error:
            db.session.rollback()
            flash(str(error), 'warning')
            return redirect(url_for('person.person_detail', person_id=relative.id))
        destination = relative.id
        if kind == 'step_parent':
            destination = request.form.get('original_person_id', type=int) or destination
    if action == 'confirm':
        save_photos(person)
    db.session.commit()
    flash('Персона добавлена' if action == 'confirm' else 'Выбрана существующая персона', 'success')
    return redirect(url_for('person.person_detail', person_id=destination))
