"""Обзор активного дерева, семейные новости и сравнение ветвей."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from family_tools import marriages_for
from gallery import pictures
from family_graph import branch_levels
from helpers import get_active_tree
from heritage import family, generations, summary
from activity import log_event
from library import favorite_people
from models import AuditLog, NewsPost, Person, Photo, Story, db
from occasions import local_day, upcoming

hub_bp = Blueprint('hub', __name__, url_prefix='/tree')


def posts(tree):
    return NewsPost.query.filter_by(tree_id=tree.id).options(
        joinedload(NewsPost.author)).order_by(NewsPost.id.desc())


def on_this_day(tree, people, marriages, today):
    events = []

    def add(day, label, person):
        if day and day.year < today.year and (day.month, day.day) == (today.month, today.day):
            events.append((day.year, label, url_for('person.person_detail', person_id=person.id)))

    for person in people.values():
        add(person.birth_date_obj, f'Рождение · {person.full_name}', person)
        add(person.death_date_obj, f'День памяти · {person.full_name}', person)
    for marriage in marriages:
        husband, wife = people[marriage.husband_id], people[marriage.wife_id]
        add(marriage.marriage_date, f'Свадьба · {husband.full_name} и {wife.full_name}', husband)
    stories = Story.query.filter_by(tree_id=tree.id, month=today.month, day=today.day).filter(
        Story.year < today.year, db.or_(~Story.people.any(), Story.people.any(
            (Person.tree_id == tree.id) & Person.deleted_at.is_(None))))
    for story in stories:
        events.append((story.year, story.title, url_for('heritage.timeline', _anchor=f'story-{story.id}')))
    return sorted(events, key=lambda event: event[0])


def dashboard():
    if not get_active_tree():
        return render_template('no_access.html'), 403
    tree, people = family()
    today = local_day()
    marriages = marriages_for(people)
    dates = upcoming(people, today, days=30, marriages=marriages)
    # Одно фото на весь день. Запрос отбирает только активные карточки этого дерева.
    gallery = pictures(tree)
    count = gallery.count()
    cover = gallery.order_by(Photo.id).offset(today.toordinal() % count).first() if count else None
    # Для общего обзора достаточно имён и дат, без содержимого журнала владельца.
    last_change = db.func.max(AuditLog.timestamp)
    changes = db.session.query(AuditLog.person_id, last_change).filter(
        AuditLog.person_id.in_(people), AuditLog.action.in_(('update', 'relationship', 'undo', 'merge'))
    ).group_by(AuditLog.person_id).order_by(last_change.desc()).limit(5)
    return render_template('home.html', tree=tree, today=today, cover=cover,
                           favorites=favorite_people(tree).limit(5).all(), posts=posts(tree).limit(3).all(),
                           recent=sorted(people.values(), key=lambda p: -p.id)[:5],
                           changes=[(people[pid], stamp) for pid, stamp in changes if stamp],
                           history=on_this_day(tree, people, marriages, today),
                           events=dates[:max(5, sum(event[0] == today for event in dates))],
                           metrics=summary(people, marriages)['metrics'])


@hub_bp.route('/news', methods=['GET', 'POST'])
@login_required
def news():
    tree = get_active_tree()
    if request.method == 'POST':
        post_id = request.form.get('id')
        post = (posts(tree).filter_by(id=int(post_id)).first_or_404()
                if post_id and post_id.isdecimal() and len(post_id) <= 18 else None)
        if post_id and not post:
            abort(400)
        if request.form.get('action') == 'delete' and post:
            log_event(tree.id, 'discussion', 'Удалена новость')
            db.session.delete(post)
        else:
            title = request.form.get('title', '').strip()
            body = request.form.get('body', '').strip()
            if not title or len(title) > 160 or not body or len(body) > 8000:
                abort(400)
            if not post:
                post = NewsPost(tree_id=tree.id, author_id=current_user.id)
                db.session.add(post)
            log_event(tree.id, 'discussion', 'Изменена новость' if post_id else 'Добавлена новость')
            post.title, post.body = title, body
        db.session.commit()
        return redirect(url_for('hub.news'))
    page = None
    if 'post' in request.args:
        post = posts(tree).filter_by(id=request.args.get('post', type=int)).first_or_404()
        page = 1 + NewsPost.query.filter_by(tree_id=tree.id).filter(NewsPost.id > post.id).count() // 15
    return render_template('news.html', tree=tree, posts=posts(tree).paginate(page=page, per_page=15))


@hub_bp.get('/compare')
@login_required
def compare():
    tree, people = family()
    mode = request.args.get('mode', 'descendants')
    if mode not in ('ancestors', 'descendants'):
        abort(400)
    roots = [request.args.get(key, type=int) for key in ('left', 'right')]
    groups, common = [], []
    if any(key in request.args for key in ('left', 'right')):
        if any(root not in people for root in roots):
            abort(404)
        if roots[0] == roots[1]:
            flash('Для сравнения выберите двух разных людей.', 'warning')
        else:
            for root in roots:
                ids = branch_levels(people, root, mode)
                branch = {i: p for i, p in people.items() if i in ids}
                groups.append(dict(root=people[root], people=branch,
                                   depth=max(generations(branch).values(), default=0)))
            common = [i for i in groups[0]['people'] if i in groups[1]['people']]
            shared = set(common)
            for group in groups:
                group['unique'] = [i for i in group['people'] if i not in shared]
    return render_template('compare.html', tree=tree, people=people, groups=groups,
                           roots=roots, common=common, mode=mode)
