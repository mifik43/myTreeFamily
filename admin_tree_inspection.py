"""Read-only, deliberately small projection for separately authorized tree review."""
from collections import defaultdict

from sqlalchemy import union_all

from models import Marriage, Person, SiblingLink, Tree, db

PAGE_SIZE = 25
RELATION_PREVIEW = 6

# No full Person ORM objects or private fields in the inspection projection.
PERSON_COLUMNS = (Person.id, Person.surname, Person.name, Person.patronymic,
                  Person.maiden_name, Person.birth_year, Person.death_year,
                  Person.father_id, Person.mother_id)


def normalized(value):
    return value.casefold().replace('ё', 'е')


def matches(search, value):
    return all(word in normalized(value) for word in normalized(search).split())


def page_rows(query, page, matcher=None):
    """Bound returned records; preserve Unicode casefold on SQLite and PostgreSQL."""
    if matcher is None:
        total = query.order_by(None).count()
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages)
        return query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE).all(), page, pages, total

    def scan(target):
        low = (target - 1) * PAGE_SIZE
        rows, total = [], 0
        # The cursor streams only selected columns, never private ORM objects.
        for row in query.yield_per(256):
            if matcher(row):
                if low <= total < low + PAGE_SIZE:
                    rows.append(row)
                total += 1
        return rows, total

    rows, total = scan(page)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > pages:
        page = pages
        rows, total = scan(page)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return rows, page, pages, total


def tree_catalog(page, search):
    query = db.session.query(Tree.id, Tree.name).order_by(Tree.name, Tree.id)
    matcher = (lambda row: matches(search, row.name)) if search else None
    rows, page, pages, total = page_rows(query, page, matcher)
    ids = [row.id for row in rows]
    counts = dict(db.session.query(Person.tree_id, db.func.count(Person.id))
                  .filter(Person.tree_id.in_(ids), Person.deleted_at.is_(None))
                  .group_by(Person.tree_id).all()) if ids else {}
    return [dict(id=row.id, name=row.name, people=counts.get(row.id, 0)) for row in rows], page, pages, total


def display(row):
    name = ' '.join(filter(None, (row.surname, row.name, row.patronymic)))
    return dict(name=name, maiden_name=row.maiden_name, birth_year=row.birth_year,
                death_year=row.death_year)


def relation_previews(tree_id, ids):
    """Cap each relation list in SQL and omit legacy foreign/deleted endpoints."""
    if not ids:
        return {}
    # Directed pairs for visible children, marriages and explicit sibling links.
    # All targets must be existing active members of this exact tree.
    def pair(source, target, kind, condition=()):
        return db.select(source.label('source_id'), target.label('target_id'),
                         db.literal(kind).label('kind')).where(source.in_(ids), *condition)

    local_children = (Person.tree_id == tree_id, Person.deleted_at.is_(None))
    local_siblings = (SiblingLink.tree_id == tree_id, SiblingLink.relation_type == 'sibling')
    pairs = union_all(
        pair(Person.father_id, Person.id, 'children', local_children),
        pair(Person.mother_id, Person.id, 'children', local_children),
        pair(Marriage.husband_id, Marriage.wife_id, 'spouses'),
        pair(Marriage.wife_id, Marriage.husband_id, 'spouses'),
        pair(SiblingLink.person1_id, SiblingLink.person2_id, 'siblings', local_siblings),
        pair(SiblingLink.person2_id, SiblingLink.person1_id, 'siblings', local_siblings),
    ).subquery()
    valid = (db.select(pairs.c.source_id, pairs.c.target_id, pairs.c.kind)
             .join(Person, Person.id == pairs.c.target_id)
             .where(Person.tree_id == tree_id, Person.deleted_at.is_(None),
                    pairs.c.source_id != pairs.c.target_id)
             .distinct().subquery())
    partition = (valid.c.source_id, valid.c.kind)
    ranked = (db.select(valid.c.source_id, valid.c.kind,
                        Person.id, Person.surname, Person.name, Person.patronymic,
                        Person.maiden_name, Person.birth_year, Person.death_year,
                        db.func.row_number().over(partition_by=partition,
                                                  order_by=(Person.surname, Person.name, Person.id)).label('num'),
                        db.func.count().over(partition_by=partition).label('total'))
              .join(Person, Person.id == valid.c.target_id)
              .where(Person.tree_id == tree_id, Person.deleted_at.is_(None)).subquery())
    groups = defaultdict(dict)
    for row in db.session.execute(db.select(ranked).where(ranked.c.num <= RELATION_PREVIEW)
                                  .order_by(ranked.c.source_id, ranked.c.kind, ranked.c.num)):
        group = groups[row.source_id].setdefault(row.kind, dict(items=[], remaining=max(0, row.total - RELATION_PREVIEW)))
        group['items'].append(display(row))
    return groups


def tree_preview(tree_id, page, search):
    query = (db.session.query(*PERSON_COLUMNS)
             .filter(Person.tree_id == tree_id, Person.deleted_at.is_(None))
             .order_by(Person.surname, Person.name, Person.id))

    def matcher(row):
        return matches(search, ' '.join(filter(None, (row.surname, row.name, row.patronymic, row.maiden_name))))

    rows, page, pages, total = page_rows(query, page, matcher if search else None)
    parent_ids = {pid for row in rows for pid in (row.father_id, row.mother_id) if pid}
    parents = {row.id: display(row) for row in db.session.query(*PERSON_COLUMNS)
               .filter(Person.tree_id == tree_id, Person.deleted_at.is_(None), Person.id.in_(parent_ids))
               } if parent_ids else {}
    groups = relation_previews(tree_id, [row.id for row in rows])
    return [dict(person=display(row), father=parents.get(row.father_id) if row.father_id != row.id else None,
                 mother=parents.get(row.mother_id) if row.mother_id != row.id else None,
                 relatives=groups.get(row.id, {})) for row in rows], page, pages, total
