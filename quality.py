"""Подсказки по наполнению карточек и проверка хронологии без изменения записей."""
from privacy import visible_note
from calendar import monthrange
from datetime import date

from models import Photo, Relocation, SiblingLink, db


def completeness(people, active=None):
    if active is None:
        active = people
    photo_ids = set(db.session.scalars(db.select(Photo.person_id).where(Photo.person_id.in_(people))))
    result = {}
    for p in people.values():
        fields = {
            'имя и фамилия': p.name.strip() and p.surname.strip(),
            'год рождения': p.birth_year,
            'полная дата рождения': p.birth_date_obj,
            'место рождения': (p.birth_city or '').strip(),
            'фотография': p.id in photo_ids,
            'родители': p.father_id in active or p.mother_id in active,
            'биографические сведения': (visible_note(p) or '').strip(),
        }
        if p.death_year or p.death_notes:
            fields['полная дата смерти'] = p.death_date_obj
        missing = [key for key, value in fields.items() if not value]
        count = len(fields) - len(missing)
        result[p.id] = dict(percent=round(100 * count / len(fields)), count=count,
                            total=len(fields), missing=missing)
    return result


def interval(year, month=None, day=None):
    """Возможные границы неполной даты, включая крайние дни."""
    if year is None and month is None and day is None:
        return None
    if not year or (month is None and day is not None):
        raise ValueError
    first = month if month is not None else 1
    last = month if month is not None else 12
    return (date(year, first, day if day is not None else 1),
            date(year, last, day if day is not None else monthrange(year, last)[1]))


def problems(people, marriages, today):
    issues = []
    dates = {}
    parents = {p.id: {p.father_id, p.mother_id} & people.keys() for p in people.values()}

    def add(message, *ids, category='dates'):
        issues.append(dict(category=category, message=message, people=[people[i] for i in dict.fromkeys(ids)]))

    def outside(pid, start, end, label):
        birth, death = dates[pid]
        if birth and end < birth[0]:
            add(label + ' раньше рождения', pid)
        if death and start > death[1]:
            add(label + ' после смерти', pid)

    for p in people.values():
        bounds = []
        for field, label in [('birth', 'рождения'), ('death', 'смерти')]:
            try:
                span = interval(*(getattr(p, field + '_' + k) for k in ('year', 'month', 'day')))
            except (ValueError, OverflowError):
                add('Некорректная дата ' + label, p.id)
                span = None
            if span and span[0] > today:
                add('Дата ' + label + ' в будущем', p.id)
            bounds.append(span)
        dates[p.id] = birth, death = bounds
        if birth and death and death[1] < birth[0]:
            add('Смерть раньше рождения', p.id)
        if p.father_id is not None and p.father_id == p.mother_id:
            add('Одна карточка указана для обоих родителей', p.id, category='links')

    def ancestor(pid, other):
        stack, seen = list(parents[pid]), set()
        while stack:
            node = stack.pop()
            if node == other:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(parents[node])
        return False

    for pid, ids in parents.items():
        child_birth = dates[pid][0]
        if ids and ancestor(pid, pid):
            add('Замкнутая цепочка родителей', pid, category='links')
        for parent_id in ids:
            birth, death = dates[parent_id]
            if birth and child_birth and birth[0] >= child_birth[1]:
                add('Родитель не старше ребёнка', parent_id, pid)
            if death and child_birth and (child_birth[0] - death[1]).days > 366:
                add('Рождение ребёнка более чем через год после смерти родителя', pid, parent_id)

    for m in marriages:
        pair = m.husband_id, m.wife_id
        if pair[0] == pair[1] or ancestor(*pair) or ancestor(*reversed(pair)):
            add('Проверьте брак между предком и потомком или с собой', *pair, category='links')
        if m.marriage_date and m.divorce_date and m.divorce_date < m.marriage_date:
            add('Развод раньше свадьбы', *pair)
        for day, label in [(m.marriage_date, 'Брак'), (m.divorce_date, 'Развод')]:
            if day:
                for pid in pair:
                    outside(pid, day, day, label)
    tree_ids = {p.tree_id for p in people.values()}
    for link in SiblingLink.query.filter(SiblingLink.relation_type == 'sibling', SiblingLink.tree_id.in_(tree_ids),
                                         SiblingLink.person1_id.in_(people), SiblingLink.person2_id.in_(people)):
        a, b = link.person1_id, link.person2_id
        if a == b or ancestor(a, b) or ancestor(b, a):
            add('Проверьте связь брата или сестры с предком или с собой', a, b, category='links')
    for move in Relocation.query.filter(Relocation.person_id.in_(people)):
        try:
            start, end = interval(move.year, move.month, move.day)
        except (ValueError, OverflowError):
            add('Некорректная дата переезда', move.person_id)
            continue
        outside(move.person_id, start, end, 'Переезд')
    return issues
