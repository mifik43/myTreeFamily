"""Проверки родственных связей при добавлении и редактировании."""
from datetime import date

from merges import is_ancestor, log_change
from models import Marriage, SiblingLink, db
from utils import parse_date


def marriage_dates(form):
    dates = []
    for key in ('marriage_date', 'divorce_date'):
        value = form.get(key, '').strip()
        if not value:
            dates.append(None)
            continue
        year, month, day, _ = parse_date(value)
        if not (year and month and day):
            raise ValueError('Укажите полную дату или оставьте поле пустым.')
        dates.append(date(year, month, day))
    if dates[0] and dates[1] and dates[1] < dates[0]:
        raise ValueError('Дата развода не может быть раньше даты свадьбы.')
    return dates


def check_pair(left, right):
    if left == right or not left.visible_relative(right) or left.is_deleted:
        raise ValueError('Выберите две разные карточки из одного дерева.')
    if is_ancestor(left, right) or is_ancestor(right, left):
        raise ValueError('Такая связь невозможна между предком и потомком.')


def add_marriage_record(left, right, wedding, divorce=None):
    check_pair(left, right)
    if left.gender == right.gender:
        raise ValueError('Проверьте выбранных супругов.')
    husband, wife = (left, right) if left.gender == 'M' else (right, left)
    if Marriage.query.filter_by(husband_id=husband.id, wife_id=wife.id).first():
        raise ValueError('Этот брак уже добавлен. Даты можно изменить в карточке супруга.')
    marriage = Marriage(husband=husband, wife=wife, marriage_date=wedding, divorce_date=divorce)
    db.session.add(marriage)
    return marriage


def marriage_description(marriage):
    wedding = marriage.marriage_date
    divorce = marriage.divorce_date
    text = 'Брак ' + (wedding.strftime('%d.%m.%Y') if wedding else 'без даты')
    if divorce:
        text += ', развод ' + divorce.strftime('%d.%m.%Y')
    return text


def log_marriage(marriage, actor_id, before=None, deleted=False):
    for person, spouse in ((marriage.husband, marriage.wife), (marriage.wife, marriage.husband)):
        log_change(person, actor_id, 'relationship',
                   f'{spouse.full_name} · {before}' if before else None,
                   None if deleted else f'{spouse.full_name} · {marriage_description(marriage)}')


class SecondParentChoiceError(ValueError):
    """The picker referred to a person no longer eligible in this family."""


def second_parent_candidates(parent):
    # Match the existing picker: current and historical spouses from this
    # tree, alive as records (a deceased relative can still be a parent).
    return sorted((person for person in parent.spouses
                   if person.id != parent.id and person.gender in ('M', 'F') and person.gender != parent.gender),
                  key=lambda person: (person.full_name.casefold(), person.id))


def second_parent_choice(parent, form):
    raw = form.getlist('second_parent_id')
    if not raw or raw == [''] or raw == ['unknown']:
        return None
    if len(raw) == 1:
        try:
            person_id = int(raw[0])
        except (TypeError, ValueError):
            pass
        else:
            person = next((person for person in second_parent_candidates(parent) if person.id == person_id), None)
            if person is not None:
                return person
    raise SecondParentChoiceError('Повторно выберите второго родителя. Прежний выбор больше недоступен.')


def attach_parent(child, parent, *, replace=False):
    if not child.visible_relative(parent) or is_ancestor(child, parent):
        raise ValueError('Нельзя сделать человека собственным предком.')
    if parent in child.spouses:
        raise ValueError('Нельзя назначить супруга родителем.')
    field = 'father_id' if parent.gender == 'M' else 'mother_id'
    if not replace and getattr(child, field) not in (None, parent.id):
        raise ValueError('Родитель уже указан. Сначала проверьте связи.')
    setattr(child, field, parent.id)


def add_direct_link(person, other, kind):
    if kind == 'sibling':
        check_pair(person, other)
    if person == other or not person.visible_relative(other):
        raise ValueError('Выберите другого человека в том же дереве.')
    left, right = sorted((person.id, other.id))
    existing = SiblingLink.query.filter_by(person1_id=left, person2_id=right).first()
    if existing:
        raise ValueError('Между этими персонами уже есть явная связь.')
    db.session.add(SiblingLink(person1_id=left, person2_id=right,
                               tree_id=person.tree_id, relation_type=kind))
