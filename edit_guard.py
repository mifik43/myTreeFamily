"""Protect profile edits from stale browser forms without exposing private data."""
import hashlib
import hmac
import json

from flask import abort, current_app, request
from flask_login import current_user

from helpers import ROLE_NAMES, get_active_persons, tree_role
from models import AuditLog, Person, TreePermission, db
from privacy import CONTACTS, can_view
from revisions import FIELDS


def token(person, role=None):
    """Opaque HMAC, bound to actor, tree, person and currently visible fields.

    Never send raw snapshot values or hashes of hidden notes to the browser.
    A visibility change invalidates an old form; a change to an already hidden
    value alone does not reveal itself through a conflict.
    """
    fields = {key: getattr(person, key) for key in FIELDS if can_view(person, key)}
    state = {'actor': current_user.id, 'tree': person.tree_id, 'person': person.id,
             'role': role or tree_role(person.tree), 'fields': fields}
    key = current_app.config['SECRET_KEY']
    if isinstance(key, str):
        key = key.encode('utf-8')
    data = json.dumps(state, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hmac.new(key, b'family-person-edit-v1\0' + data, hashlib.sha256).hexdigest()


def lock_person(tree, person_id):
    """Take the write lock before reading current fields and checking the token."""
    if db.engine.dialect.name == 'sqlite':
        # SQLite does not implement SELECT FOR UPDATE; serialize writers first.
        db.session.execute(db.update(Person).where(Person.id == person_id,
            Person.tree_id == tree.id, Person.deleted_at.is_(None)).values(id=Person.id))
    return get_active_persons(tree.id).filter_by(id=person_id).populate_existing().with_for_update().first_or_404()


def lock_conflict(error):
    """Only expected database lock/serialization failures are user conflicts."""
    original = error.orig
    sqlite_code = getattr(original, 'sqlite_errorcode', 0) or 0
    return ((sqlite_code & 255) in (5, 6) or getattr(original, 'pgcode', None) in ('40001', '40P01', '55P03'))


def live_role(tree, person):
    """Re-read and lock shared grants; use the same conservative precedence."""
    if tree.user_id == current_user.id:
        return 'owner'
    grants = TreePermission.query.filter_by(tree_id=tree.id, user_id=current_user.id).populate_existing().with_for_update().all()
    roles = [g.role for g in grants if g.role in ROLE_NAMES]
    rank = {name: index for index, name in enumerate(ROLE_NAMES)}
    role = min(roles, key=rank.get) if roles else None
    if role == 'editor':
        return role
    if role == 'author' and AuditLog.query.filter_by(person_id=person.id, user_id=current_user.id, action='create').first():
        return role
    abort(403)


def valid_token(person, role):
    supplied = request.form.getlist('edit_token')
    return len(supplied) == 1 and len(supplied[0]) == 64 and supplied[0].isascii() and hmac.compare_digest(supplied[0], token(person, role))


def conflict_values(person):
    """Only echo draft/current values for fields still visible to this actor.

    A stale editor who lost access to a note does not get the note or any
    attacker-supplied replacement echoed back. Uploaded files are not retained.
    """
    rows = []
    for key in ('surname', 'name', 'patronymic', 'gender', 'maiden_name',
                'birth_date_input', 'birth_notes', 'is_dead', 'death_date_input', 'death_notes',
                'birth_city', 'extra_info', *CONTACTS):
        if key in FIELDS and not can_view(person, key):
            continue
        if key == 'is_dead':
            actual = 'Да' if person.death_year or person.death_notes else 'Нет'
            proposed = 'Да' if request.form.get(key) == '1' else 'Нет'
            label = 'Умер(ла)'
        elif key in ('birth_date_input', 'death_date_input'):
            actual = person.date_input(key.split('_')[0])
            proposed = request.form.get(key, '')
            label = 'Дата рождения' if key.startswith('birth') else 'Дата смерти'
        else:
            actual = getattr(person, key) or ''
            proposed = request.form.get(key, '')
            label = FIELDS[key]
            if key == 'gender':
                names = {'M': 'Мужской', 'F': 'Женский'}
                actual, proposed = names.get(actual, actual), names.get(proposed, proposed)
        # Bound reflected draft data; it is not saved and HTML autoescape remains on.
        actual, proposed = str(actual), str(proposed)[:10000]
        if actual != proposed:
            rows.append({'label': label, 'actual': actual, 'proposed': proposed})
    return rows
