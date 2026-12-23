from privacy import visible_note
from models import Person
from merges import compatible
from datetime import datetime
import re


def find_duplicates(surname, name, patronymic, birth_year, tree, maiden_name=None, gender=None):
    # До сохранения проверяем только своё дерево. Обмен доступен владельцу после сохранения.
    draft = Person(surname=surname, name=name, patronymic=patronymic,
                   birth_year=birth_year, maiden_name=maiden_name, gender=gender)
    query = Person.query.filter_by(tree_id=tree.id, deleted_at=None)
    return [person for person in query if compatible(draft, person)]


def parse_date(date_str):
    if not date_str:
        return None, None, None, None
    date_str = date_str.strip()
    for fmt in ('%d.%m.%Y', '%d.%m.%y', '%d %B %Y', '%d %b %Y', '%Y-%m-%d'):
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.year, dt.month, dt.day, None
        except ValueError:
            continue
    m = re.match(r'^(\d{4})$', date_str)
    if m:
        return int(m.group(1)), None, None, None
    for pat in (r'^(\d{1,2})\.(\d{4})$', r'^(\d{4})-(\d{1,2})$'):
        m = re.match(pat, date_str)
        if m:
            if pat.startswith(r'^(\d{1,2})'):
                month, year = int(m.group(1)), int(m.group(2))
            else:
                year, month = int(m.group(1)), int(m.group(2))
            if 1 <= month <= 12:
                return year, month, None, None
    return None, None, None, date_str


def event_date(form, event):
    """Единый разбор полей создания, редактирования и добавления родственника."""
    if event == 'death' and form.get('is_dead') != '1':
        return None, None, None, None
    year, month, day, unparsed = parse_date(form.get(event + '_date_input'))
    notes = '; '.join(filter(None, (unparsed, form.get(event + '_notes', '').strip())))
    if event == 'death' and not year and not notes:
        notes = 'Дата неизвестна'
    return year, month, day, notes or None


def apply_filters(persons, search_query=None, ye=False, birth_year_from=None,
                  birth_year_to=None, birth_city_search=None, extra_info_search=None):
    """Применяет фильтры к списку персон и возвращает отфильтрованный список."""
    if search_query:
        def normalize(value):
            value = value.casefold()
            return value.replace('ё', 'е') if ye else value

        terms = normalize(search_query).split()
        persons = [p for p in persons if all(
            term in normalize(p.full_name + ' ' + (p.maiden_name or '')) for term in terms
        )]

    if birth_year_from:
        try:
            year_from = int(birth_year_from)
            persons = [p for p in persons if p.birth_year and p.birth_year >= year_from]
        except ValueError:
            pass
    if birth_year_to:
        try:
            year_to = int(birth_year_to)
            persons = [p for p in persons if p.birth_year and p.birth_year <= year_to]
        except ValueError:
            pass
    if birth_city_search:
        persons = [p for p in persons if p.birth_city and birth_city_search.lower() in p.birth_city.lower()]
    if extra_info_search:
        needle = extra_info_search.lower()
        persons = [p for p in persons if needle in (visible_note(p) or '').lower()]
    return persons
