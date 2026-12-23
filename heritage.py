"""Датированные события семьи и сводка по активным карточкам дерева."""
from collections import Counter, defaultdict, deque
from dataclasses import dataclass

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import login_required
from sqlalchemy.orm import joinedload, selectinload

from family_tools import marriages_for
from gallery import pictures
from helpers import get_active_persons, get_active_tree
from notifications import notify_linked
from activity import log_event
from models import Notice, Relocation, Photo, PhotoInfo, Person, Story, db
from utils import parse_date

heritage_bp = Blueprint('heritage', __name__, url_prefix='/tree')
KINDS = {'birth': 'Рождение', 'wedding': 'Брак', 'divorce': 'Развод',
         'death': 'Уход из жизни', 'move': 'Переезд', 'story': 'История', 'photo': 'Снимок'}


@dataclass
class Entry:
    year: int
    month: int | None
    day: int | None
    kind: str
    people: list
    title: str
    place: str = ''
    body: str = ''
    source_id: int | None = None

    @property
    def date(self):
        return '.'.join(f'{v:02d}' for v in (self.day, self.month, self.year) if v)

    @property
    def names(self):
        return ', '.join(p.full_name for p in self.people)


def timeline_entries(tree, people, marriages):
    events = []
    for p in people.values():
        for kind in ('birth', 'death'):
            year = getattr(p, kind + '_year')
            if year:
                events.append(Entry(year, getattr(p, kind + '_month'), getattr(p, kind + '_day'),
                                    kind, [p], KINDS[kind], p.birth_city if kind == 'birth' else '',
                                    getattr(p, kind + '_notes') or ''))
    for m in marriages:
        for kind, day in [('wedding', m.marriage_date), ('divorce', m.divorce_date)]:
            if day:
                events.append(Entry(day.year, day.month, day.day, kind,
                                    [people[m.husband_id], people[m.wife_id]], KINDS[kind]))
    for move in Relocation.query.filter(Relocation.person_id.in_(people)):
        events.append(Entry(move.year, move.month, move.day, 'move', [people[move.person_id]],
                            'Переезд', f'{move.origin} → {move.destination}', move.note, move.id))
    for story in Story.query.filter_by(tree_id=tree.id).options(selectinload(Story.people)):
        participants = [p for p in story.people if p.id in people]
        if story.people and not participants:
            continue
        events.append(Entry(story.year, story.month, story.day, 'story', participants,
                            story.title, story.place, story.body, story.id))
    photos = pictures(tree).join(PhotoInfo).filter(PhotoInfo.year.is_not(None)).options(
        joinedload(Photo.info), selectinload(Photo.tags))
    for photo in photos:
        ids = dict.fromkeys([photo.person_id] + [t.person_id for t in photo.tags])
        events.append(Entry(photo.info.year, None, None, 'photo', [people[i] for i in ids if i in people],
                            photo.info.caption or KINDS['photo'], photo.info.place, source_id=photo.id))
    return sorted(events, key=lambda e: (e.year, e.month or 0, e.day or 0, e.title, e.names))


def generations(people):
    """Длина самой длинной известной цепочки предков для каждой карточки."""
    children = defaultdict(list)
    pending = {}
    for p in people.values():
        parents = {p.father_id, p.mother_id} & people.keys()
        pending[p.id] = len(parents)
        for parent in parents:
            children[parent].append(p.id)
    queue = deque(i for i, count in pending.items() if not count)
    depth = dict.fromkeys(people, 1)
    while queue:
        parent = queue.popleft()
        for child in children[parent]:
            depth[child] = max(depth[child], depth[parent] + 1)
            pending[child] -= 1
            if not pending[child]:
                queue.append(child)
    return {i: depth[i] if not pending[i] else 0 for i in people}


def summary(people, marriages):
    depth = generations(people)
    ages = []
    people_list = list(people.values())
    for p in people_list:
        start, end = p.birth_date_obj, p.death_date_obj
        if start and end and start <= end:
            age = end.year - start.year - ((end.month, end.day) < (start.month, start.day))
            ages.append((age, p))
    ages.sort(key=lambda pair: -pair[0])

    def common(field):
        labels = {}
        counts = Counter()
        for p in people_list:
            label = (getattr(p, field) or '').strip()
            if label:
                key = label.casefold().replace('ё', 'е')
                labels.setdefault(key, label)
                counts[key] += 1
        return [(labels[k], n) for k, n in counts.most_common(8)]

    decades = Counter(p.birth_year // 10 * 10 for p in people_list if p.birth_year)
    metrics = {'Персоны': len(people), 'Поколения': max(depth.values(), default=0),
               'Браки': len(marriages), 'Известен год рождения': sum(decades.values())}
    return dict(metrics=metrics, depth=depth, oldest=ages[:8],
                average=round(sum(age for age, _ in ages) / len(ages), 1) if ages else None,
                known=len(ages), charts={'Имена': common('name'), 'Фамилии': common('surname'),
                    'Места рождения': common('birth_city'),
                    'Рождения по десятилетиям': [(f'{n}-е', decades[n]) for n in sorted(decades)]})


def family():
    tree = get_active_tree()
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name, Person.id)}
    return tree, people


@heritage_bp.get('/timeline')
@login_required
def timeline():
    tree, people = family()
    entries = timeline_entries(tree, people, marriages_for(people))
    person_id = request.args.get('person', type=int)
    if person_id is not None and person_id not in people:
        abort(404)
    kind = request.args.get('kind', '')
    query = request.args.get('q', '').strip()
    start, end = request.args.get('start', type=int), request.args.get('end', type=int)
    if start and end and start > end:
        start, end = end, start
    entries = [e for e in entries if (not person_id or people[person_id] in e.people)
               and (not start or e.year >= start) and (not end or e.year <= end)
               and (not kind or e.kind == kind)
               and query.casefold() in f'{e.title} {e.names} {e.place or ""} {e.body}'.casefold()]
    return render_template('timeline.html', tree=tree, entries=entries, people=people,
                           selected=person_id, kind=kind, kinds=KINDS, search=query, start=start, end=end)


@heritage_bp.route('/stories/new', methods=['GET', 'POST'])
@heritage_bp.route('/stories/<int:story_id>/edit', methods=['GET', 'POST'])
@login_required
def edit(story_id=None):
    tree, people = family()
    story = Story.query.filter_by(id=story_id, tree_id=tree.id).first_or_404() if story_id else Story(tree_id=tree.id)
    previous = {p.id for p in story.people if p.id in people}
    selected = previous if story_id else {request.args.get('person', type=int)}
    when = '.'.join(str(v) for v in (story.day, story.month, story.year) if v)
    if request.method == 'POST':
        when = request.form.get('date', '').strip()
        year, month, day, error = parse_date(when)
        title, place, body = (request.form.get(k, '').strip() for k in ('title', 'place', 'body'))
        try:
            selected = {int(v) for v in request.form.getlist('person_ids')}
        except ValueError:
            abort(400)
        if not selected <= people.keys():
            abort(404)
        if not year or error:
            flash('Укажите год, месяц и год или полную дату.', 'warning')
        elif not 1 <= len(title) <= 200 or not 1 <= len(body) <= 12000 or len(place) > 200:
            flash('Проверьте заголовок, место и текст истории.', 'warning')
        else:
            story.year, story.month, story.day = year, month, day
            story.title, story.place, story.body = title, place, body
            story.people = [people[i] for i in sorted(selected)] + [p for p in story.people if p.deleted_at]
            log_event(tree.id, 'history', 'Изменена история' if story_id else 'Добавлена история')
            db.session.add(story)
            db.session.flush()
            removed = previous - selected
            if removed:
                Notice.query.filter(Notice.story_id == story.id, Notice.person_id.in_(removed)).delete()
            notify_linked(tree, selected - previous, story_id=story.id)
            db.session.commit()
            return redirect(url_for('heritage.timeline', _anchor=f'story-{story.id}'))
    return render_template('story.html', tree=tree, story=story, people=people, selected=selected, when=when)


@heritage_bp.post('/stories/<int:story_id>/delete')
@login_required
def delete(story_id):
    tree = get_active_tree()
    story = Story.query.filter_by(tree_id=tree.id, id=story_id).first_or_404()
    log_event(tree.id, 'history', 'Удалена история')
    db.session.delete(story)
    db.session.commit()
    return redirect(url_for('heritage.timeline'))


@heritage_bp.get('/statistics')
@login_required
def statistics():
    tree, people = family()
    return render_template('statistics.html', tree=tree, **summary(people, marriages_for(people)))


@heritage_bp.get('/export/book')
@login_required
def book():
    from family_book import render_book
    tree, people = family()
    marriages = marriages_for(people)
    output = render_book(tree, people, marriages, summary(people, marriages),
                         timeline_entries(tree, people, marriages))
    response = send_file(output, mimetype='application/pdf', as_attachment=True,
                         download_name=f'family-book-{tree.id}.pdf')
    response.cache_control.no_store = True
    return response
