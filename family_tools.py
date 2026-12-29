"""События, родство и данные для печати в пределах одного дерева."""
from collections import defaultdict, deque
from datetime import date

from models import Marriage, SiblingLink

MONTHS = ('Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
          'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь')


def marriages_for(people):
    return Marriage.query.filter(Marriage.husband_id.in_(people.keys()),
                                 Marriage.wife_id.in_(people.keys())).all()


def annual_date(source, year):
    if not source or source.year > year:
        return None
    try:
        return source.replace(year=year)
    except ValueError:
        # 29 февраля показываем в последний день февраля.
        return date(year, 2, 28)


def birthday_label(person, day):
    if not any((person.death_year, person.death_month, person.death_day, person.death_notes)):
        return 'День рождения'
    if person.death_year:
        if day.year < person.death_year:
            return 'День рождения'
        if day.year == person.death_year:
            death = person.death_date_obj
            if death and day < death:
                return 'День рождения'
            # With only a known month, an earlier month is definitely before
            # death; the same month (or an unknown month) is uncertain.
            if not death and person.death_month and 1 <= person.death_month <= 12 and day.month < person.death_month:
                return 'День рождения'
    return 'Дата рождения'


def family_events(people, marriages, year):
    events = []

    for p in people.values():
        born = p.birth_date_obj
        birthday = annual_date(born, year)
        if birthday:
            events.append((birthday, birthday_label(p, birthday), p, None, born))
        death = p.death_date_obj
        memorial = annual_date(death, year)
        if memorial:
            events.append((memorial, 'День памяти', p, None, death))
    for m in marriages:
        anniversary = annual_date(m.marriage_date, year)
        # The marriage still existed before its actual dissolution date,
        # even if the anniversary and divorce occurred in the same year.
        if anniversary and (not m.divorce_date or anniversary < m.divorce_date):
            events.append((anniversary, 'Годовщина свадьбы', people[m.husband_id], people[m.wife_id], m.marriage_date))
    return sorted(events, key=lambda e: (e[0], e[2].full_name))


def ancestors(people, start):
    # Для каждого предка храним ближайшего потомка на пути к началу.
    paths = {start: (0, None)}
    queue = deque([start])
    while queue:
        child = queue.popleft()
        for parent in (people[child].father_id, people[child].mother_id):
            if parent in people and parent not in paths:
                paths[parent] = (paths[child][0] + 1, child)
                queue.append(parent)
    return paths


def blood_label(up, down, male):
    if up == 0 or down == 0:
        n = up or down
        if up:
            first, second = ('отец', 'дедушка') if male else ('мать', 'бабушка')
        else:
            first, second = ('сын', 'внук') if male else ('дочь', 'внучка')
        return first if n == 1 else 'пра' * (n - 2) + second
    if up == down:
        prefix = {1: '', 2: 'двоюродный ' if male else 'двоюродная ',
                  3: 'троюродный ' if male else 'троюродная '}.get(up)
        if prefix is not None:
            return prefix + ('брат' if male else 'сестра')
    if (up, down) == (2, 1):
        return 'дядя' if male else 'тётя'
    if (up, down) == (1, 2):
        return 'племянник' if male else 'племянница'
    return 'родственник по общему предку' if male else 'родственница по общему предку'


def kinship(people, start, end, tree_id):
    """Родство второго человека по отношению к первому. Сначала ищем общего предка."""
    if start == end:
        return 'один и тот же человек', None, [(people[start], '')]
    a, b = ancestors(people, start), ancestors(people, end)
    common = a.keys() & b.keys()
    male = people[end].gender == 'M'
    if common:
        ancestor = min(common, key=lambda k: (a[k][0] + b[k][0], k))
        up, down = a[ancestor][0], b[ancestor][0]

        def branch(paths):
            path = []
            node = ancestor
            while node is not None:
                path.append(node)
                node = paths[node][1]
            return path

        ids = branch(a)[::-1] + branch(b)[1:]
        path = [(people[start], '')]
        for i, key in enumerate(ids[1:]):
            p = people[key]
            relation = ('отец' if p.gender == 'M' else 'мать') if i < up else (
                'сын' if p.gender == 'M' else 'дочь')
            path.append((p, relation))
        return blood_label(up, down, male), up + down, path

    graph = defaultdict(list)

    def connect(left, right, forward, reverse):
        if left in people and right in people:
            graph[left].append((right, forward))
            graph[right].append((left, reverse))

    for p in people.values():
        child = 'сын' if p.gender == 'M' else 'дочь'
        connect(p.id, p.father_id, 'отец', child)
        connect(p.id, p.mother_id, 'мать', child)
    for link in SiblingLink.query.filter_by(tree_id=tree_id, relation_type='sibling'):
        left, right = link.person1_id, link.person2_id
        if left in people and right in people:
            connect(left, right, 'брат' if people[right].gender == 'M' else 'сестра',
                    'брат' if people[left].gender == 'M' else 'сестра')
    for m in marriages_for(people):
        connect(m.husband_id, m.wife_id, 'бывшая жена' if m.divorce_date else 'жена',
                'бывший муж' if m.divorce_date else 'муж')

    queue = deque([start])
    previous = {start: (None, '')}
    while queue and end not in previous:
        key = queue.popleft()
        for other, label in graph[key]:
            if other not in previous:
                previous[other] = key, label
                queue.append(other)
    if end not in previous:
        return 'связь не найдена', None, []
    path = []
    node = end
    while node is not None:
        node_id, label = previous[node]
        path.append((people[node], label))
        node = node_id
    return (path[0][1] if len(path) == 2 else 'семейная связь'), None, path[::-1]


def ordered_branch(people, start=None):
    """Обходим каждую карточку один раз, даже при нескольких общих предках."""
    children = defaultdict(list)
    roots = []
    for p in people.values():
        parents = [k for k in (p.father_id, p.mother_id) if k in people]
        for parent in parents:
            children[parent].append(p.id)
        if not parents:
            roots.append(p.id)
    seen, lines = set(), []
    for key in [start] if start else roots + list(people):
        stack = [(key, 0)]
        while stack:
            node, depth = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            lines.append((people[node], depth))
            stack.extend((child, depth + 1) for child in reversed(children[node]))
    return lines
