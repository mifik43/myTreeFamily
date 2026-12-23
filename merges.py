"""Поиск совпадений и операции с карточками в одной транзакции."""
from collections import defaultdict

from sqlalchemy.orm import joinedload

from activity import log_person
from privacy import merge_privacy
from models import Favorite, GraphPosition, Notice, PhotoTag, utc_now, AuditLog, Marriage, MergeRequest, Person, SiblingLink, Tree, db


def normalize(value):
    return ' '.join((value or '').casefold().replace('ё', 'е').split())


def match_keys(person):
    return {(normalize(surname), normalize(person.name))
            for surname in (person.surname, person.maiden_name) if normalize(surname)}


def compatible(left, right):
    if left.gender != right.gender or not match_keys(left) & match_keys(right):
        return False
    for field in ('patronymic', 'birth_year', 'birth_month', 'birth_day'):
        a, b = getattr(left, field), getattr(right, field)
        if a and b and normalize(str(a)) != normalize(str(b)):
            return False
    return True


def duplicate_pairs(tree, include_other_trees):
    # Индекс по имени и обеим фамилиям, в том числе для кириллицы в SQLite.
    own = Person.query.filter_by(tree_id=tree.id, deleted_at=None).order_by(Person.id).all()
    by_key = defaultdict(dict)
    local, external = [], []
    for person in own:
        for other in candidates(person, by_key):
            local.append((other, person))
        for key in match_keys(person):
            by_key[key][person.id] = person
    if include_other_trees and own:
        others = Person.query.join(Tree).filter(
            Person.deleted_at.is_(None), Tree.user_id != tree.user_id,
            Tree.owner.has()
        ).options(joinedload(Person.tree).joinedload(Tree.owner)).order_by(Person.id)
        for other in others.yield_per(250):
            for source in candidates(other, by_key):
                external.append((source, other))
    return local, external


def candidates(person, by_key):
    seen = set()
    for key in sorted(match_keys(person)):
        for other in by_key.get(key, {}).values():
            if other.id not in seen and compatible(person, other):
                seen.add(other.id)
                yield other


def related_requests(ids):
    return MergeRequest.query.filter(db.or_(
        MergeRequest.source_person_id.in_(ids), MergeRequest.target_person_id.in_(ids)
    ))


def cancel_pending(ids):
    related_requests(ids).filter_by(status='pending').update(
        {'status': 'cancelled', 'resolved_at': utc_now()}, synchronize_session=False
    )


def log_change(person, user_id, action, before=None, after=None):
    log_person(person, user_id, action)
    db.session.add(AuditLog(person=person, user_id=user_id, action=action,
                            old_values=before, new_values=after))


def share_birth_data(source, target, request_id):
    # Однократный обмен только указанными в форме полями. Родство и фото приватны.
    for person, other in ((target, source), (source, target)):
        before = (person.date_input('birth'), person.birth_city)
        for field in ('birth_year', 'birth_month', 'birth_day', 'birth_city'):
            if not getattr(person, field) and getattr(other, field):
                setattr(person, field, getattr(other, field))
        after = (person.date_input('birth'), person.birth_city)
        if before != after:
            cancel_pending([person.id])
        log_change(person, person.tree.user_id, 'merge',
                   ', '.join(filter(None, before)),
                   f"Запрос №{request_id} · " + ', '.join(filter(None, after)))


def is_ancestor(person, descendant):
    stack = [descendant]
    seen = set()
    while stack:
        current = stack.pop()
        if current.id == person.id:
            return True
        if current.id not in seen:
            seen.add(current.id)
            stack.extend(p for p in (current.father, current.mother) if p)
    return False


def merge_local(primary, secondary, user_id):
    """Сохранить основную запись, перенести ссылки до удаления дубликата."""
    if not compatible(primary, secondary):
        raise ValueError('У карточек различаются имя, фамилия, пол, отчество или дата рождения.')
    if is_ancestor(primary, secondary) or is_ancestor(secondary, primary):
        raise ValueError('Нельзя объединить предка и потомка.')
    for field in ('father_id', 'mother_id', 'death_year', 'death_month', 'death_day'):
        a, b = getattr(primary, field), getattr(secondary, field)
        if a and b and a != b:
            raise ValueError('Различаются родители или даты смерти. Сначала уточните данные.')
    if related_requests([secondary.id]).filter_by(status='accepted').first():
        raise ValueError('У дубликата есть подтверждённое слияние. Выберите его основной карточкой.')

    cancel_pending([primary.id, secondary.id])
    merge_privacy(primary, secondary)
    for field in ('father_id', 'mother_id', 'maiden_name', 'birth_year', 'birth_month',
                  'birth_day', 'birth_notes', 'birth_city', 'death_year', 'death_month',
                  'death_day', 'death_notes', 'patronymic', 'social_ok', 'social_vk',
                  'social_mail', 'social_telegram', 'photo'):
        if not getattr(primary, field):
            setattr(primary, field, getattr(secondary, field))
    if secondary.extra_info and secondary.extra_info != primary.extra_info:
        primary.extra_info = '\n'.join(filter(None, (primary.extra_info, secondary.extra_info)))
    for child in list(secondary.children_father):
        child.father = primary
    for child in list(secondary.children_mother):
        child.mother = primary
    if secondary.identity_link:
        if primary.identity_link:
            raise ValueError('Обе карточки привязаны к аккаунтам. Сначала снимите одну привязку.')
        secondary.identity_link.person = primary
    Notice.query.filter_by(person_id=secondary.id).update({'person_id': primary.id})
    for tag in list(secondary.photo_tags):
        if not db.session.get(PhotoTag, (tag.photo_id, primary.id)):
            db.session.add(PhotoTag(photo_id=tag.photo_id, person_id=primary.id, x=tag.x, y=tag.y))
        secondary.photo_tags.remove(tag)
    for doc in list(secondary.documents) + list(secondary.stories) + list(secondary.articles):
        if primary not in doc.people:
            doc.people.append(primary)
        doc.people.remove(secondary)
    for item in list(secondary.memories) + list(secondary.relocations):
        item.person = primary
    for item in Favorite.query.filter_by(tree_id=primary.tree_id, person_id=secondary.id).all():
        if not db.session.get(Favorite, (item.user_id, item.tree_id, primary.id)):
            item.person_id = primary.id
    for pos in GraphPosition.query.filter_by(person_id=secondary.id).all():
        if not db.session.get(GraphPosition, (pos.user_id, pos.tree_id, primary.id)):
            pos.person_id = primary.id
    for photo in list(secondary.photos):
        photo.person = primary
    for comment in list(secondary.comments):
        comment.person = primary
    for log in list(secondary.audit_logs):
        if log.action == 'create':
            log.action = 'merged_create'
        log.person = primary

    for marriage in secondary.marriages_as_husband + secondary.marriages_as_wife:
        husband = primary if marriage.husband_id == secondary.id else marriage.husband
        wife = primary if marriage.wife_id == secondary.id else marriage.wife
        if husband == wife:
            raise ValueError('Нельзя объединить супругов.')
        existing = Marriage.query.filter_by(husband_id=husband.id, wife_id=wife.id).first()
        if existing:
            existing.marriage_date = existing.marriage_date or marriage.marriage_date
            existing.divorce_date = existing.divorce_date or marriage.divorce_date
            db.session.delete(marriage)
        else:
            marriage.husband, marriage.wife = husband, wife

    for link in secondary.sibling_links_1 + secondary.sibling_links_2:
        other = link.person2 if link.person1_id == secondary.id else link.person1
        left, right = sorted((primary, other), key=lambda p: p.id)
        existing = SiblingLink.query.filter_by(person1_id=left.id, person2_id=right.id).first()
        if existing and existing.relation_type != link.relation_type:
            raise ValueError('Различаются типы родственных связей.')
        if left == right or existing:
            db.session.delete(link)
        else:
            link.person1, link.person2 = left, right
    related_requests([secondary.id]).delete(synchronize_session=False)
    log_change(primary, user_id, 'merge', secondary.full_name, primary.full_name)
    db.session.flush()
    db.session.delete(secondary)
