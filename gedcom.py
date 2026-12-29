"""Поддерживаемые записи GEDCOM для обмена данными семейного дерева."""
from privacy import visible_note
from datetime import date
from graphlib import TopologicalSorter
from dataclasses import dataclass
from collections import defaultdict
from types import SimpleNamespace

from models import Marriage, Person, db
from merges import compatible, match_keys
from utils import parse_date

MONTHS = 'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split()


def parse_gedcom_date(value):
    parts = value.upper().split()
    if len(parts) in (2, 3) and parts[-2] in MONTHS:
        month = MONTHS.index(parts[-2]) + 1
        try:
            day = int(parts[0]) if len(parts) == 3 else None
            year = int(parts[-1])
            date(year, month, day or 1)
            return year, month, day, None
        except ValueError:
            pass
    return parse_date(value)


def format_date(year, month, day):
    return ' '.join(str(part) for part in (day, MONTHS[month - 1] if month else None, year) if part)


def single_line(value):
    # Text fields must not inject new GEDCOM records or control characters.
    return ' '.join((value or '').replace('\x00', '').splitlines())


def dump_tree(people, marriages):
    lines = ['0 HEAD', '1 SOUR FamilyTree', '1 GEDC', '2 VERS 5.5.1',
             '2 FORM LINEAGE-LINKED', '1 CHAR UTF-8']
    refs = {p.id: f'@I{i}@' for i, p in enumerate(people, 1)}
    families = {(m.husband_id, m.wife_id): m for m in marriages
                if m.husband_id in refs and m.wife_id in refs}
    children = {}
    for p in people:
        parents = (p.father_id if p.father_id in refs else None,
                   p.mother_id if p.mother_id in refs else None)
        if any(parents):
            families.setdefault(parents, None)
            children.setdefault(parents, []).append(p.id)

    links = {p.id: [] for p in people}
    family_lines = []
    for i, (parents, marriage) in enumerate(families.items(), 1):
        ref = f'@F{i}@'
        family_lines.append(f'0 {ref} FAM')
        for tag, parent in zip(('HUSB', 'WIFE'), parents):
            if parent:
                family_lines.append(f'1 {tag} {refs[parent]}')
                links[parent].append(f'1 FAMS {ref}')
        if marriage:
            family_lines.append('1 MARR Y')
            if marriage.marriage_date:
                d = marriage.marriage_date
                family_lines.append('2 DATE ' + format_date(d.year, d.month, d.day))
            if marriage.divorce_date:
                d = marriage.divorce_date
                family_lines.extend(['1 DIV', '2 DATE ' + format_date(d.year, d.month, d.day)])
        for child in children.get(parents, []):
            family_lines.append(f'1 CHIL {refs[child]}')
            links[child].append(f'1 FAMC {ref}')

    for person in people:
        given = ' '.join(filter(None, (single_line(person.name), single_line(person.patronymic))))
        lines.extend([f'0 {refs[person.id]} INDI', f'1 NAME {given} /{single_line(person.surname)}/',
                      f'2 GIVN {single_line(person.name)}', f'2 SURN {single_line(person.surname)}'])
        if person.patronymic:
            lines.append(f'2 _PATR {single_line(person.patronymic)}')
        if person.maiden_name:
            lines.append(f'2 _MAIDEN {single_line(person.maiden_name)}')
        lines.append('1 SEX ' + person.gender)
        for tag, event in [('BIRT', 'birth'), ('DEAT', 'death')]:
            value = format_date(*(getattr(person, event + '_' + part)
                                  for part in ('year', 'month', 'day')))
            notes = getattr(person, event + '_notes')
            place = person.birth_city if tag == 'BIRT' else None
            if value or place or notes:
                lines.append('1 ' + tag)
                if value:
                    lines.append('2 DATE ' + value)
                if place:
                    lines.append('2 PLAC ' + single_line(place))
                if notes:
                    lines.append('2 NOTE ' + single_line(notes))
        note = visible_note(person)
        if note:
            lines.append('1 NOTE ' + '\n2 CONT '.join(note.replace('\x00', '').splitlines()))
        lines.extend(links[person.id])
    return '\n'.join(lines + family_lines + ['0 TRLR']).encode('utf-8')


# Bound resource use before parsing or touching the database.
MAX_GEDCOM_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 5000
MAX_LINES = 150000


@dataclass
class ImportPlan:
    persons: dict
    parents: dict
    marriages: list
    warnings: dict


def read_records(content):
    individuals, families, refs = {}, [], set()
    record = None
    kind = section = None
    for number, line in enumerate(content.splitlines(), 1):
        if number > MAX_LINES or len(line) > 16000 or '\x00' in line:
            raise ValueError('Превышен допустимый размер GEDCOM.')
        if not line.strip():
            continue
        parts = line.strip().split(maxsplit=2)
        if len(parts) < 2 or not parts[0].isascii() or not parts[0].isdigit() or len(parts[0]) > 2:
            raise ValueError('Неверная строка GEDCOM.')
        level, tag = int(parts[0]), parts[1]
        value = parts[2] if len(parts) == 3 else ''
        if level == 0:
            kind, section, record = value, None, {}
            if kind in ('INDI', 'FAM'):
                if not (tag.startswith('@') and tag.endswith('@') and 3 <= len(tag) <= 128) or tag in refs:
                    raise ValueError('Повторяющийся или неверный идентификатор записи.')
                refs.add(tag)
            if kind == 'INDI':
                individuals[tag] = record
                if len(individuals) > MAX_RECORDS:
                    raise ValueError('Слишком много персон в одном файле.')
            elif kind == 'FAM':
                record['children'] = []
                record['ref'] = tag
                families.append(record)
                if len(families) > MAX_RECORDS:
                    raise ValueError('Слишком много семей в одном файле.')
        elif level == 1 and record is not None:
            section = tag
            if tag == 'CHIL' and kind == 'FAM':
                record['children'].append(value)
            elif kind == 'INDI' and tag in ('FAMC','FAMS'):
                record.setdefault(tag + '_refs', []).append(value)
            else:
                if kind == 'FAM' and tag in ('HUSB','WIFE') and tag in record and record[tag] != value:
                    raise ValueError('Противоречащие друг другу сведения о родителях.')
                record[tag] = value
        elif level == 2 and section and record is not None:
            if section == 'NOTE' and tag == 'CONT':
                record['NOTE'] += '\n' + value
            else:
                record[section + '.' + tag] = value
    if not individuals:
        raise ValueError('В файле нет персон.')
    legacy = '1 SOUR FamilyTree' in content and '1 DEST GEDCOM' in content
    return individuals, families, legacy


def checked_length(fields):
    for key, limit in {'surname': 100, 'name': 100, 'patronymic': 100, 'maiden_name': 100,
                       'birth_city': 200, 'birth_notes': 200, 'death_notes': 200, 'extra_info': 10000}.items():
        value = fields.get(key)
        if value is not None and len(value) > limit:
            raise ValueError('Слишком длинное поле персоны.')


def plan_tree(content):
    """Validate relationships and schema limits entirely in memory; no ORM writes."""
    individuals, families, legacy = read_records(content)
    people = {}
    family_refs = {family['ref']: family for family in families}
    for key, fields in individuals.items():
        for role, refs in (('FAMC', fields.get('FAMC_refs', [])), ('FAMS', fields.get('FAMS_refs', []))):
            for ref in refs:
                family = family_refs.get(ref)
                if family is None or (role == 'FAMC' and key not in family['children']) or (role == 'FAMS' and key not in (family.get('HUSB'), family.get('WIFE'))):
                    raise ValueError('Не найдена или противоречива семейная ссылка.')
    warnings = {'unknown_gender': 0, 'unparsed_dates': 0, 'missing_name': 0}
    for key, fields in individuals.items():
        name_parts = fields.get('NAME', '').split('/')
        names = name_parts[0].strip().split(maxsplit=1)
        surname = name_parts[1].strip() if len(name_parts) > 1 else ''
        name = names[0] if names else ''
        patronymic = names[1] if len(names) > 1 else ''
        if legacy:
            surname, name, patronymic = name, patronymic, surname
        surname, name = fields.get('NAME.SURN') or surname, fields.get('NAME.GIVN') or name
        if not surname or not name:
            warnings['missing_name'] += 1
        if fields.get('SEX') not in ('F','M'):
            warnings['unknown_gender'] += 1
        person = dict(surname=surname or 'Неизвестно', name=name or 'Имя',
                      patronymic=fields.get('NAME._PATR') or patronymic or None,
                      maiden_name=fields.get('NAME._MAIDEN') or fields.get('NAME.NICK'),
                      gender='F' if fields.get('SEX') == 'F' else 'M',
                      birth_city=fields.get('BIRT.PLAC'), extra_info=fields.get('NOTE'))
        for event, tag in [('birth', 'BIRT'), ('death', 'DEAT')]:
            year, month, day, notes = parse_gedcom_date(fields.get(tag + '.DATE', ''))
            if year is not None and not 1 <= year <= 9999:
                raise ValueError('Некорректный год.')
            if notes:
                warnings['unparsed_dates'] += 1
            notes = '; '.join(filter(None, (notes, fields.get(tag + '.NOTE'))))
            for part, value in zip(('year', 'month', 'day', 'notes'), (year, month, day, notes or None)):
                person[event + '_' + part] = value
        checked_length(person)
        people[key] = person
    parents, marriages = {key: {} for key in people}, []
    for family in families:
        husband, wife = family.get('HUSB'), family.get('WIFE')
        for ref in (husband, wife, *family['children']):
            if ref is not None and ref not in people:
                raise ValueError('Семья ссылается на отсутствующую персону.')
        if husband and husband == wife:
            raise ValueError('Одна персона указана обоими родителями.')
        if husband and wife and ('MARR' in family or 'DIV' in family or legacy):
            year, month, day, notes = parse_gedcom_date(family.get('MARR.DATE', ''))
            wedding = date(year, month, day) if year and month and day else None
            year, month, day, divorce_notes = parse_gedcom_date(family.get('DIV.DATE', ''))
            divorce = date(year, month, day) if year and month and day else None
            warnings['unparsed_dates'] += bool(notes) + bool(divorce_notes)
            if divorce and wedding and divorce < wedding:
                raise ValueError('Развод раньше свадьбы.')
            marriages.append((husband, wife, wedding, divorce))
        for child in family['children']:
            if child in (husband, wife):
                raise ValueError('Неверная родственная связь.')
            for field, parent in (('father_id', husband), ('mother_id', wife)):
                if parent:
                    if parents[child].get(field) not in (None, parent):
                        raise ValueError('Противоречащие друг другу сведения о родителях.')
                    if parent in parents[child].values() and parents[child].get(field) != parent:
                        raise ValueError('Одна персона указана обоими родителями.')
                    parents[child][field] = parent
    TopologicalSorter({key: list(refs.values()) for key, refs in parents.items()}).prepare()
    return ImportPlan(people, parents, marriages, warnings)


def preview_tree(plan, tree_id):
    """Count possible matches only within the selected tree; never merge automatically."""
    incoming = {key: SimpleNamespace(**fields) for key, fields in plan.persons.items()}
    index = defaultdict(set)
    for key, person in incoming.items():
        for match in match_keys(person):
            index[match].add(key)
    matches = set()
    for existing in Person.query.filter_by(tree_id=tree_id, deleted_at=None).with_entities(
            Person.surname, Person.name, Person.maiden_name, Person.gender, Person.patronymic,
            Person.birth_year, Person.birth_month, Person.birth_day).yield_per(500):
        candidates = set().union(*(index[match] for match in match_keys(existing))) - matches
        matches.update(key for key in candidates if compatible(incoming[key], existing))
    return {'persons': len(incoming), 'parents': sum(len(refs) for refs in plan.parents.values()),
            'marriages': len(plan.marriages), 'duplicates': len(matches), **plan.warnings}


def load_plan(plan, tree_id):
    people = {key: Person(tree_id=tree_id, **fields) for key, fields in plan.persons.items()}
    db.session.add_all(people.values())
    db.session.flush()
    for husband, wife, wedding, divorce in plan.marriages:
        db.session.add(Marriage(husband=people[husband], wife=people[wife], marriage_date=wedding, divorce_date=divorce))
    for key, refs in plan.parents.items():
        for field, parent in refs.items():
            setattr(people[key], field, people[parent].id)
    return len(people)


def load_tree(content, tree_id):
    return load_plan(plan_tree(content), tree_id)
