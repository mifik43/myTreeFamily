"""Доступ к заметкам и контактам. Проверка выполняется и для междеревного поиска."""
from flask import has_request_context, request
from flask_login import current_user

from helpers import available_permissions
from models import CardPrivacy, Person, db

GROUPS = {'notes': 'Биографические заметки', 'contacts': 'Контакты и соцсети'}
CONTACTS = ('social_ok', 'social_vk', 'social_telegram', 'social_mail')


def can_view(person, field):
    group = 'notes' if field == 'extra_info' else 'contacts' if field in CONTACTS else None
    if not group or not person.id:
        return True
    if not has_request_context():
        policy = db.session.get(CardPrivacy, person.id)
        return not policy or group not in policy.audiences
    if not current_user.is_authenticated:
        return False
    # Один запрос на дерево, даже если проверяем все карточки для отчёта.
    cache = request.environ.setdefault('family.card_privacy', {})
    if person.tree_id not in cache:
        tree = next((p.tree for p in available_permissions() if p.tree_id == person.tree_id), None)
        if not tree:
            return False
        restricted = {}
        if tree.user_id != current_user.id:
            rows = db.session.query(CardPrivacy).join(Person).filter(Person.tree_id == tree.id)
            for row in rows:
                restricted[row.person_id] = {key for key, ids in row.audiences.items() if current_user.id not in ids}
        cache[tree.id] = restricted
    return group not in cache[person.tree_id].get(person.id, ())


def visible_note(person):
    return person.extra_info if can_view(person, 'extra_info') else None


def set_policy(person_id, audiences):
    policy = db.session.get(CardPrivacy, person_id)
    if not audiences:
        if policy:
            db.session.delete(policy)
    elif policy:
        policy.audiences = audiences
    else:
        db.session.add(CardPrivacy(person_id=person_id, audiences=audiences))


def revoke_access(tree_id, user_id):
    for policy in CardPrivacy.query.join(Person).filter(Person.tree_id == tree_id):
        policy.audiences = {key: [uid for uid in ids if uid != user_id]
                            for key, ids in policy.audiences.items()}


def merge_privacy(primary, secondary):
    # После слияния сохраняем только общие разрешения к объединённому тексту.
    combined = {}
    for person in (primary, secondary):
        policy = db.session.get(CardPrivacy, person.id)
        if policy:
            for group, ids in policy.audiences.items():
                combined[group] = sorted(set(ids).intersection(combined.get(group, ids)))
    set_policy(primary.id, combined)
