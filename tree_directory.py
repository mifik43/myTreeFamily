"""Bound the directory page without changing graph or Unicode search semantics."""
from dataclasses import dataclass

from helpers import get_active_persons
from models import Person, db
from privacy import visible_note

PAGE_SIZE = 50
FILTER_KEYS = ('surname', 'search', 'ye', 'birth_year_from', 'birth_year_to',
               'birth_city_search', 'extra_info_search')
DISPLAY_COLUMNS = (Person.id, Person.tree_id, Person.surname, Person.name, Person.patronymic,
                   Person.birth_year, Person.birth_month, Person.birth_day, Person.birth_notes, Person.birth_city)


def masculine_surname(s):
    if s.endswith(('ова', 'ева', 'ёва', 'ина', 'ына')):
        return s[:-1]
    if s.endswith(('ская', 'цкая')):
        return s[:-2] + 'ий'
    return s


def year(value):
    try:
        parsed = int(value)
        # Out-of-database-range years cannot match any legitimate stored date.
        return max(-2147483648, min(2147483647, parsed))
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class DirectoryFilter:
    surname: str = ''
    search: str = ''
    ye: bool = False
    year_from: str = ''
    year_to: str = ''
    city: str = ''
    note: str = ''

    @classmethod
    def from_args(cls, args):
        return cls(args.get('surname', '').strip(), args.get('search', '').strip(), args.get('ye') == '1',
                   args.get('birth_year_from', '').strip(), args.get('birth_year_to', '').strip(),
                   args.get('birth_city_search', '').strip(), args.get('extra_info_search', '').strip())

    def filter_years(self, query):
        low, high = year(self.year_from), year(self.year_to)
        if low is not None:
            query = query.filter(Person.birth_year != 0, Person.birth_year >= low)
        if high is not None:
            query = query.filter(Person.birth_year != 0, Person.birth_year <= high)
        return query

    @property
    def text_filter(self):
        return bool((self.surname and self.surname != 'Все') or self.search or self.city or self.note)

    def text_matches(self, person):
        if self.surname and self.surname != 'Все' and masculine_surname(person.surname) != self.surname:
            return False
        if self.search:
            def normalize(value):
                value = value.casefold()
                return value.replace('ё', 'е') if self.ye else value
            name = ' '.join(filter(None, (person.surname, person.name, person.patronymic)))
            value = normalize(name + ' ' + (person.maiden_name or ''))
            if not all(term in value for term in normalize(self.search).split()):
                return False
        if self.city and (not person.birth_city or self.city.lower() not in person.birth_city.lower()):
            return False
        if self.note and self.note.lower() not in (visible_note(person) or '').lower():
            return False
        return True


def directory_base(tree_id):
    return get_active_persons(tree_id=tree_id)


def directory_surnames(tree_id):
    # Distinct column values only, not person rows or private note contents.
    return sorted({masculine_surname(row[0]) for row in directory_base(tree_id).with_entities(Person.surname).distinct()})


def directory_page(tree_id, filters, page):
    """Fast SQL paging when possible; bounded memory exact Unicode filtering otherwise.

    The fallback intentionally preserves existing Python casefold and visibility
    policy on SQLite and PostgreSQL instead of using database-specific LOWER()
    (SQLite's built-in LOWER does not handle Cyrillic consistently).
    """
    query = filters.filter_years(directory_base(tree_id)).order_by(Person.surname, Person.name, Person.id)
    offset = (page - 1) * PAGE_SIZE
    if not filters.text_filter:
        count = query.order_by(None).with_entities(db.func.count(Person.id)).scalar()
        rows = query.with_entities(*DISPLAY_COLUMNS).offset(offset).limit(PAGE_SIZE).all()
        return rows, count
    columns = [Person.id, Person.tree_id, Person.surname, Person.name, Person.patronymic, Person.maiden_name,
               Person.birth_city]
    if filters.note:
        columns.append(Person.extra_info)
    ids, count = [], 0
    for candidate in query.with_entities(*columns).yield_per(256):
        if filters.text_matches(candidate):
            if offset <= count < offset + PAGE_SIZE:
                ids.append(candidate.id)
            count += 1
    rows = (directory_base(tree_id).filter(Person.id.in_(ids)).order_by(Person.surname, Person.name, Person.id)
            .with_entities(*DISPLAY_COLUMNS).all()) if ids else []
    return rows, count


def directory_display(row):
    """Return existing template-compatible labels without loading ORM relationships."""
    from types import SimpleNamespace
    name = ' '.join(filter(None, (row.surname, row.name, row.patronymic)))
    date = row.birth_notes or '.'.join(str(part) for part in (row.birth_day, row.birth_month, row.birth_year) if part) or 'неизвестно'
    return SimpleNamespace(id=row.id, tree_id=row.tree_id, surname=row.surname, name=row.name,
                           patronymic=row.patronymic, birth_year=row.birth_year, birth_city=row.birth_city,
                           full_name=name, birth_display=date)
