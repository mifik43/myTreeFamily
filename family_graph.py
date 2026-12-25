"""Данные интерактивного графа. На входе только доступные карточки активного дерева."""
from collections import defaultdict, deque
from itertools import combinations

from flask import abort, url_for

from family_tools import ancestors, blood_label, kinship, marriages_for
from family_layout import family_layout
from models import GraphPosition, Identity, Photo, SiblingLink, db
from occasions import local_day


def branch_levels(people, root, direction):
    """Расстояние от начальной карточки по кратчайшему пути, в том числе при циклах."""
    if direction == 'ancestors':
        return {key: pair[0] for key, pair in ancestors(people, root).items()}
    children = defaultdict(list)
    for person in people.values():
        for parent in (person.mother_id, person.father_id):
            if parent in people:
                children[parent].append(person.id)
    levels = {root: 0}
    queue = deque([root])
    while queue:
        parent = queue.popleft()
        for child in children[parent]:
            if child not in levels:
                levels[child] = levels[parent] + 1
                queue.append(child)
    return levels


def family_edges(tree_id, people, *, inferred_siblings=True):
    edges = []
    by_parent = defaultdict(list)
    for person in people.values():
        for pid, role in ((person.father_id, 'отец'), (person.mother_id, 'мать')):
            if pid in people:
                edges.append({'from': pid, 'to': person.id, 'kind': 'parents', 'arrows': 'to', 'label': role})
                by_parent[pid].append(person.id)
    for marriage in marriages_for(people):
        dates = []
        if marriage.marriage_date:
            dates.append(marriage.marriage_date.strftime('%d.%m.%Y'))
        if marriage.divorce_date:
            dates.append('развод ' + marriage.divorce_date.strftime('%d.%m.%Y'))
        label = 'брак' + (' (' + ' · '.join(dates) + ')' if dates else '')
        edges.append({'kind': 'marriages', 'from': marriage.husband_id, 'to': marriage.wife_id,
                      'dashes': True, 'label': label, 'color': {'color': '#bd5d48'}})

    siblings, explicit_siblings = set(), set()
    if inferred_siblings:
        for group in by_parent.values():
            siblings.update(combinations(sorted(set(group)), 2))
    links = SiblingLink.query.filter_by(tree_id=tree_id).filter(
        SiblingLink.person1_id.in_(people.keys()), SiblingLink.person2_id.in_(people.keys()))
    for link in links:
        if link.relation_type == 'sibling':
            pair = tuple(sorted((link.person1_id, link.person2_id)))
            siblings.add(pair)
            explicit_siblings.add(pair)
        elif link.relation_type == 'godparent':
            edges.append({'kind': 'godparents', 'from': link.person1_id, 'to': link.person2_id,
                          'dashes': True, 'label': 'крёстный/крёстная', 'color': {'color': '#83569b'}})
    for left, right in sorted(siblings):
        edges.append({'kind': 'siblings', 'from': left, 'to': right, 'dashes': True,
                      'label': 'брат/сестра', 'color': {'color': '#43833f'},
                      'inferred': (left, right) not in explicit_siblings})
    return edges


def graph_nodes(people, levels, mode):
    portraits = {}
    photos = db.select(Photo.person_id, Photo.id, Photo.filename).where(
        Photo.person_id.in_(people)).order_by(Photo.id)
    for pid, photo_id, filename in db.session.execute(photos):
        if pid not in portraits or people[pid].photo == filename:
            portraits[pid] = photo_id
    today = local_day()
    nodes = []
    for p in people.values():
        born, end = p.birth_date_obj, p.death_date_obj
        if not (p.death_year or p.death_month or p.death_day or p.death_notes):
            end = today
        age = None
        if born and end and born <= end <= today:
            age = end.year - born.year - ((end.month, end.day) < (born.month, born.day))
        generation = levels.get(p.id)
        relation = ''
        if generation and mode in ('ancestors', 'descendants'):
            up = generation if mode == 'ancestors' else 0
            relation = (blood_label(up, generation - up, p.gender == 'M') if generation <= 5
                        else f'Поколение {generation}')
        nodes.append({
            'id': p.id, 'label': p.full_name, 'full_name': p.full_name,
            'initials': (p.name[:1] + p.surname[:1]).upper(),
            'portrait': url_for('gallery.preview', photo_id=portraits[p.id], size='avatar')
                        if p.id in portraits else None,
            'age': age, 'relation': relation,
            'birth_year': p.birth_year, 'death_year': p.death_year,
            'birth_date': p.birth_display if p.birth_year or p.birth_notes else '',
            'death_date': p.death_display if p.death_year or p.death_notes else '',
            'city': p.birth_city or '', 'gender': p.gender, 'surname': p.surname, 'generation': generation
        })
    return nodes


def graph_data(tree, persons, user_id, args):
    people = {p.id: p for p in persons}
    mode = args.get('branch', 'all')
    focus = args.get('focus', type=int)
    depth = args.get('depth', default=0, type=int)
    if mode not in ('all', 'ancestors', 'descendants', 'path') or (
            'depth' in args and args['depth'] not in ('0', '1', '2', '3', '4', '5')):
        abort(400)
    if ('focus' in args or mode != 'all') and focus not in people:
        abort(404)

    positions, levels, relation = {}, {}, None
    if mode == 'path':
        target = args.get('target', type=int)
        if target not in people:
            abort(404)
        relation, _, path = kinship(people, focus, target, tree.id)
        people = {p.id: p for p, _ in path}
        levels = {key: index for index, key in enumerate(people)}
        edges = [{'from': prev.id, 'to': current.id, 'kind': 'path', 'arrows': 'to', 'label': label}
                 for (prev, _), (current, label) in zip(path, path[1:])]
    else:
        if mode != 'all':
            levels = branch_levels(people, focus, mode)
            people = {key: people[key] for key, level in levels.items() if not depth or level <= depth}
        else:
            positions = {pos.person_id: dict(x=pos.x, y=pos.y) for pos in GraphPosition.query.filter_by(
                tree_id=tree.id, user_id=user_id).filter(GraphPosition.person_id.in_(people.keys()))}
        edges = family_edges(tree.id, people)

    if mode == "path":
        hierarchy = dict(positions={pid: dict(x=0, y=level * 210, generation=level, component=0)
                                    for pid, level in levels.items()}, issues=0)
    else:
        hierarchy = family_layout(people, edges)
        edges = hierarchy["edges"]
    nodes = graph_nodes(people, levels, mode)
    identity = db.session.get(Identity, (user_id, tree.id))
    mine = identity.person_id if identity and identity.person_id in people else None
    return dict(nodes=nodes, edges=edges, positions=positions, focus=focus, graph_mode=mode,
                depth=depth, relation=relation, mine=mine, persons=list(people.values()), hierarchy=hierarchy)


def hierarchy_data(tree, persons):
    """Read-only ordinary tree; avoid a quadratic clique of inferred siblings."""
    people = {p.id: p for p in persons}
    result = family_layout(people, family_edges(tree.id, people, inferred_siblings=False))
    result['component_people'] = defaultdict(list)
    for p in persons:
        result['component_people'][result['positions'][p.id]['component']].append(p)
    for group in result['component_people'].values():
        group.sort(key=lambda p: (result['positions'][p.id]['generation'],
                                  result['positions'][p.id]['x']))
    return result
