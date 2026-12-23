"""Поддерживаемые записи GEDCOM для обмена данными семейного дерева."""
from privacy import visible_note
from datetime import date
from graphlib import TopologicalSorter

from models import Marriage, Person, db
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
        given = ' '.join(filter(None, (person.name, person.patronymic)))
        lines.extend([f'0 {refs[person.id]} INDI', f'1 NAME {given} /{person.surname}/',
                      f'2 GIVN {person.name}', f'2 SURN {person.surname}'])
        if person.patronymic:
            lines.append(f'2 _PATR {person.patronymic}')
        if person.maiden_name:
            lines.append(f'2 _MAIDEN {person.maiden_name}')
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
                    lines.append('2 PLAC ' + place)
                if notes:
                    lines.append('2 NOTE ' + notes)
        note = visible_note(person)
        if note:
            lines.append('1 NOTE ' + '\n2 CONT '.join(note.splitlines()))
        lines.extend(links[person.id])
    return '\n'.join(lines + family_lines + ['0 TRLR']).encode('utf-8')


def read_records(content):
    individuals, families = {}, []
    record = None
    kind = section = None
    for line in content.splitlines():
        if not line.strip():
            continue
        parts = line.strip().split(maxsplit=2)
        if len(parts) < 2 or not parts[0].isdigit():
            raise ValueError('Неверная строка GEDCOM')
        level, tag = int(parts[0]), parts[1]
        value = parts[2] if len(parts) == 3 else ''
        if level == 0:
            kind, section, record = value, None, {}
            if kind == 'INDI':
                if tag in individuals:
                    raise ValueError('Повторяющийся идентификатор')
                individuals[tag] = record
            elif kind == 'FAM':
                record['children'] = []
                families.append(record)
        elif level == 1 and record is not None:
            section = tag
            if tag == 'CHIL' and kind == 'FAM':
                record['children'].append(value)
            else:
                record[tag] = value
        elif level == 2 and section:
            if section == 'NOTE' and tag == 'CONT':
                record['NOTE'] += '\n' + value
            else:
                record[section + '.' + tag] = value
    if not individuals:
        raise ValueError('В файле нет персон')
    # В ранних выгрузках приложения NAME содержал «Фамилия Имя /Отчество/».
    legacy = '1 SOUR FamilyTree' in content and '1 DEST GEDCOM' in content
    return individuals, families, legacy


def load_tree(content, tree_id):
    individuals, families, legacy = read_records(content)
    people = {}
    for key, fields in individuals.items():
        name_parts = fields.get('NAME', '').split('/')
        names = name_parts[0].strip().split(maxsplit=1)
        surname = name_parts[1].strip() if len(name_parts) > 1 else ''
        name = names[0] if names else ''
        patronymic = names[1] if len(names) > 1 else ''
        if legacy:
            surname, name, patronymic = name, patronymic, surname
        person = Person(tree_id=tree_id, surname=fields.get('NAME.SURN') or surname or 'Неизвестно',
                        name=fields.get('NAME.GIVN') or name or 'Имя',
                        patronymic=fields.get('NAME._PATR') or patronymic or None,
                        maiden_name=fields.get('NAME._MAIDEN') or fields.get('NAME.NICK'),
                        gender='F' if fields.get('SEX') == 'F' else 'M',
                        birth_city=fields.get('BIRT.PLAC'), extra_info=fields.get('NOTE'))
        for event, tag in [('birth', 'BIRT'), ('death', 'DEAT')]:
            year, month, day, notes = parse_gedcom_date(fields.get(tag + '.DATE', ''))
            notes = '; '.join(filter(None, (notes, fields.get(tag + '.NOTE'))))
            for part, value in zip(('year', 'month', 'day', 'notes'), (year, month, day, notes or None)):
                setattr(person, event + '_' + part, value)
        people[key] = person
    db.session.add_all(people.values())
    db.session.flush()
    for family in families:
        husband = people.get(family.get('HUSB'))
        wife = people.get(family.get('WIFE'))
        if husband and husband == wife:
            raise ValueError('Одна персона указана обоими родителями')
        if husband and wife and ('MARR' in family or 'DIV' in family or legacy):
            year, month, day, _ = parse_gedcom_date(family.get('MARR.DATE', ''))
            wedding = date(year, month, day) if year and month and day else None
            year, month, day, _ = parse_gedcom_date(family.get('DIV.DATE', ''))
            divorce = date(year, month, day) if year and month and day else None
            if divorce and wedding and divorce < wedding:
                raise ValueError('Развод раньше свадьбы')
            db.session.add(Marriage(husband=husband, wife=wife, marriage_date=wedding, divorce_date=divorce))
        for child_key in family['children']:
            child = people.get(child_key)
            if child:
                if child in (husband, wife):
                    raise ValueError('Неверная родственная связь')
                for field, parent in (('father_id', husband), ('mother_id', wife)):
                    if parent:
                        if getattr(child, field) not in (None, parent.id):
                            raise ValueError('Противоречащие друг другу сведения о родителях')
                        setattr(child, field, parent.id)
    # prepare отклоняет циклы до фиксации импорта, в том числе через несколько поколений.
    TopologicalSorter({p.id: [i for i in (p.father_id, p.mother_id) if i]
                       for p in people.values()}).prepare()
    return len(people)
