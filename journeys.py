"""Подтверждённые переезды и отдельный слой мест рождения."""
from collections import Counter

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from activity import log_event
from flask_login import login_required

from helpers import geocode, get_active_persons, get_active_tree
from models import Person, Relocation, db
from utils import parse_date

journeys_bp = Blueprint('journeys', __name__, url_prefix='/tree/moves')


def map_page(tree, people):
    selected = request.args.get('person', type=int)
    if selected is not None and selected not in people:
        abort(404)
    start, end = request.args.get('start', type=int), request.args.get('end', type=int)
    if start and end and start > end:
        start, end = end, start

    def matches(pid, year):
        return ((not selected or pid == selected) and (not start or (year and year >= start))
                and (not end or (year and year <= end)))

    places = [p for p in people.values() if p.birth_city and matches(p.id, p.birth_year)]
    moves = [m for m in Relocation.query.filter(Relocation.person_id.in_(people)).order_by(
        Relocation.year, Relocation.month, Relocation.day, Relocation.id) if matches(m.person_id, m.year)]
    born = Counter(p.birth_city for p in places)
    routes = Counter((m.origin, m.destination) for m in moves)
    comparisons = Counter()
    for p in places:
        for pid in (p.father_id, p.mother_id):
            parent = people.get(pid)
            if parent and parent.birth_city and parent.birth_city != p.birth_city:
                comparisons[parent.birth_city, p.birth_city] += 1
    compare = request.args.get('compare') == '1'
    edges = [dict(origin=a, destination=b, count=n, actual=True) for (a, b), n in routes.items()]
    if compare:
        edges.extend(dict(origin=a, destination=b, count=n, actual=False) for (a, b), n in comparisons.items())
    cities = sorted(set(born) | {edge[key] for edge in edges for key in ('origin', 'destination')})
    interactive = bool(current_app.config.get('YANDEX_MAPS_API_KEY')) and request.args.get('geo') == '1'
    points = []
    for city in cities:
        lat, lon = geocode(city) if interactive else (None, None)
        points.append(dict(city=city, born=born[city], coords=[lat, lon] if None not in (lat, lon) else None))
    return render_template('map.html', tree=tree, people=people, selected=selected, start=start, end=end,
                           places=places, moves=moves, points=points, edges=edges, compare=compare,
                           interactive=interactive, missing=sum(not p['coords'] for p in points))


@journeys_bp.route('/new', methods=['GET', 'POST'])
@journeys_bp.route('/<int:move_id>/edit', methods=['GET', 'POST'])
@login_required
def edit(move_id=None):
    tree = get_active_tree()
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name)}
    move = Relocation.query.filter(Relocation.id == move_id, Relocation.person_id.in_(people)).first_or_404() if move_id else None
    selected = move.person_id if move else request.args.get('person', type=int)
    if request.method == 'POST':
        selected = request.form.get('person_id', type=int)
        if selected not in people:
            abort(404)
        origin, destination, note = (request.form.get(key, '').strip() for key in ('origin', 'destination', 'note'))
        year, month, day, error = parse_date(request.form.get('date', ''))
        if not year or error:
            flash('Укажите год, месяц и год или полную дату переезда.', 'warning')
        elif (not origin or not destination or origin.casefold() == destination.casefold()
              or max(len(origin), len(destination)) > 200 or len(note) > 1000):
            flash('Укажите два разных места и проверьте длину описания.', 'warning')
        else:
            if move is None:
                move = Relocation()
                db.session.add(move)
            move.person_id = selected
            move.origin, move.destination, move.note = origin, destination, note
            move.year, move.month, move.day = year, month, day
            log_event(tree.id, 'history', 'Изменён переезд' if move_id else 'Добавлен переезд', person=people[selected])
            db.session.commit()
            return redirect(url_for('main.tree_map', person=selected, _anchor=f'move-{move.id}'))
    return render_template('move.html', tree=tree, move=move, people=people, selected=selected)


@journeys_bp.post('/<int:move_id>/delete')
@login_required
def delete(move_id):
    tree = get_active_tree()
    move = Relocation.query.join(Person).filter(Relocation.id == move_id, Person.tree_id == tree.id,
                                               Person.deleted_at.is_(None)).first_or_404()
    pid = move.person_id
    log_event(tree.id, 'history', 'Удалён переезд', person=move.person)
    db.session.delete(move)
    db.session.commit()
    return redirect(url_for('main.tree_map', person=pid))
