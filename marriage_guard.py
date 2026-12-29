"""Scoped snapshot validation for existing marriage date edits and deletion."""
import hashlib
import hmac
import json

from flask import current_app, request
from flask_login import current_user

from helpers import tree_role
from models import Marriage, Person, db


def token(marriage, tree, role=None):
    state = {'actor': current_user.id, 'tree': tree.id, 'role': role or tree_role(tree),
             'marriage': marriage.id, 'husband': marriage.husband_id, 'wife': marriage.wife_id,
             'wedding': marriage.marriage_date.isoformat() if marriage.marriage_date else None,
             'divorce': marriage.divorce_date.isoformat() if marriage.divorce_date else None}
    key = current_app.config['SECRET_KEY']
    if isinstance(key, str):
        key = key.encode('utf-8')
    raw = json.dumps(state, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hmac.new(key, b'family-marriage-edit-v1\0' + raw, hashlib.sha256).hexdigest()


def lock_marriage(tree, person_id, marriage_id):
    # Scope the write lock to a marriage between two active people in this
    # tree. The same row serializes edits from either spouse's profile.
    active = db.select(Person.id).where(Person.tree_id == tree.id, Person.deleted_at.is_(None))
    condition = ((Marriage.id == marriage_id) &
                 ((Marriage.husband_id == person_id) | (Marriage.wife_id == person_id)) &
                 Marriage.husband_id.in_(active) & Marriage.wife_id.in_(active))
    if db.engine.dialect.name == 'sqlite':
        db.session.execute(db.update(Marriage).where(condition).values(id=Marriage.id))
    return Marriage.query.filter(condition).populate_existing().with_for_update().first_or_404()


def valid(marriage, tree, role):
    supplied = request.form.getlist('marriage_token')
    return (len(supplied) == 1 and len(supplied[0]) == 64 and supplied[0].isascii()
            and hmac.compare_digest(supplied[0], token(marriage, tree, role)))
