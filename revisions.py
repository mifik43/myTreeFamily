"""Отмена последней правки полей карточки без изменения связей или вложений."""
from activity import log_person
from privacy import can_view
from models import AuditLog, PersonRevision, db

FIELDS = {
    'surname': 'Фамилия', 'name': 'Имя', 'patronymic': 'Отчество', 'gender': 'Пол',
    'maiden_name': 'Девичья фамилия', 'birth_year': 'Год рождения', 'birth_month': 'Месяц рождения',
    'birth_day': 'День рождения', 'birth_notes': 'Примечание к рождению', 'birth_city': 'Место рождения',
    'death_year': 'Год смерти', 'death_month': 'Месяц смерти', 'death_day': 'День смерти',
    'death_notes': 'Примечание к смерти', 'extra_info': 'Заметки', 'social_ok': 'Одноклассники',
    'social_vk': 'ВКонтакте', 'social_telegram': 'Telegram', 'social_mail': 'Почта',
}


def snapshot(person):
    return {key: getattr(person, key) for key in FIELDS}


def record(person, user_id, before, name, action='update'):
    log = AuditLog(person=person, user_id=user_id, action=action,
                   old_values=name, new_values=person.full_name)
    after = snapshot(person)
    if before != after:
        log.revision = PersonRevision(tree_id=person.tree_id, person_id=person.id,
                                      before=before, after=after)
    log_person(person, user_id, action)
    db.session.add(log)


def applicable(person, log):
    revision = log and log.revision
    return bool(revision and not person.is_deleted and log.person_id == person.id == revision.person_id
                and revision.tree_id == person.tree_id and revision.before.keys() == FIELDS.keys()
                and revision.after == snapshot(person)
                and all(can_view(person, key) for key in FIELDS if revision.before[key] != revision.after[key]))
