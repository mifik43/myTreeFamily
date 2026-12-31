"""Поиск по семейным материалам с проверкой доступа для каждого дерева."""
from privacy import visible_note
from flask import Blueprint, abort, redirect, render_template, request, session, url_for
from flask_login import login_required
from sqlalchemy.orm import joinedload, selectinload

from documents import CATEGORIES, FIELDS, visible
from gallery import pictures
from helpers import available_permissions, get_active_persons, get_active_tree
from library import TOPICS
from memories import records
from merges import normalize
from models import Album, Article, Comment, Document, Memory, NewsPost, Person, Photo, Relocation, Story

search_bp = Blueprint('search', __name__)
SECTIONS = {'people': 'Люди', 'articles': 'Энциклопедия', 'documents': 'Документы',
            'stories': 'Истории', 'photos': 'Фотографии', 'albums': 'Альбомы',
            'audio': 'Аудио', 'moves': 'Переезды', 'news': 'Новости', 'comments': 'Комментарии'}
PER_PAGE = 20


def sources(tree, section):
    """Выдаёт материалы в устойчивом порядке. Приватный текст отсекается до поиска."""
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name, Person.id)}

    def names(group):
        return ', '.join(p.full_name for p in group if p.id in people)

    if not section or section == 'people':
        for p in people.values():
            yield 'people', p.id, p.full_name, [p.maiden_name, p.birth_city, p.birth_display, p.birth_year,
                                                p.death_year, p.death_notes, visible_note(p)], None
    if not section or section == 'articles':
        query = Article.query.filter_by(tree_id=tree.id).options(selectinload(Article.people))
        for a in query.order_by(Article.title, Article.id):
            yield 'articles', a.id, a.title, [TOPICS[a.category], names(a.people), a.source, a.body], None
    if not section or section == 'documents':
        query = visible(tree).options(selectinload(Document.people), joinedload(Document.transcript))
        for d in query.order_by(Document.id.desc()).yield_per(30):
            fields = [CATEGORIES.get(d.category), d.description, d.date, names(d.people),
                      *(getattr(d, key) for key in FIELDS), d.transcript.content if d.transcript else '']
            yield 'documents', d.id, d.title, fields, None
    if not section or section == 'stories':
        query = Story.query.filter_by(tree_id=tree.id).options(selectinload(Story.people))
        for s in query.order_by(Story.id.desc()):
            if not s.people or any(p.id in people for p in s.people):
                yield 'stories', s.id, s.title, [s.year, s.place, names(s.people), s.body], None
    if not section or section == 'photos':
        query = pictures(tree).options(joinedload(Photo.info), selectinload(Photo.tags))
        for photo in query.order_by(Photo.id.desc()):
            owner = people[photo.person_id].full_name
            fields = [owner, *(people[t.person_id].full_name for t in photo.tags if t.person_id in people)]
            if photo.info:
                fields.extend([photo.info.place, photo.info.year])
            yield 'photos', photo.id, (photo.info and photo.info.caption) or owner, fields, None
    if not section or section == 'albums':
        for album in Album.query.filter_by(tree_id=tree.id).order_by(Album.id.desc()):
            yield 'albums', album.id, album.title, [], None
    if not section or section == 'audio':
        for m in records(tree).order_by(Memory.id.desc()):
            yield 'audio', m.id, m.title, [people[m.person_id].full_name, m.description], None
    if not section or section == 'moves':
        for move in Relocation.query.filter(Relocation.person_id.in_(people)).order_by(Relocation.id.desc()):
            yield 'moves', move.id, f'{move.origin} → {move.destination}', [
                people[move.person_id].full_name, move.when, move.note], move.person_id
    if not section or section == 'news':
        for post in NewsPost.query.filter_by(tree_id=tree.id).order_by(NewsPost.id.desc()):
            yield 'news', post.id, post.title, [post.body], None
    if not section or section == 'comments':
        for c in Comment.query.filter(Comment.person_id.in_(people)).order_by(Comment.id.desc()):
            yield 'comments', c.id, people[c.person_id].full_name, [c.body], c.person_id


def destination(section, key, parent):
    if section == 'people':
        return url_for('person.person_detail', person_id=key)
    if section == 'articles':
        return url_for('library.article', article_id=key)
    if section == 'documents':
        return url_for('documents.index', _anchor=f'document-{key}')
    if section == 'stories':
        return url_for('heritage.timeline', _anchor=f'story-{key}')
    if section == 'photos':
        return url_for('gallery.detail', photo_id=key)
    if section == 'albums':
        return url_for('gallery.index', album=key)
    if section == 'audio':
        return url_for('memories.index', _anchor=f'audio-{key}')
    if section == 'moves' and parent:
        return url_for('main.tree_map', person=parent, _anchor=f'move-{key}')
    if section == 'news':
        return url_for('hub.news', post=key, _anchor=f'post-{key}')
    if section == 'comments' and parent:
        return url_for('person.person_detail', person_id=parent, _anchor=f'comment-{key}')
    abort(400)


@search_bp.get('/search')
@login_required
def index():
    tree = get_active_tree()
    query = request.args.get('q', '').strip()
    section = request.args.get('section', '')
    scope = request.args.get('scope', 'current')
    if len(query) > 160 or (section and section not in SECTIONS) or scope not in ('current', 'all'):
        abort(400)
    trees = {tree.id: tree}
    if scope == 'all':
        trees.update({p.tree_id: p.tree for p in available_permissions()})
    page = max(1, request.args.get('page', 1, type=int))
    terms = normalize(query).split()
    results, count = [], 0
    if terms:
        for source in trees.values():
            for kind, key, title, fields, parent in sources(source, section):
                text = ' · '.join(str(v) for v in fields if v)
                search_text = normalize(title + ' ' + text)
                if not all(term in search_text for term in terms):
                    continue
                count += 1
                if (page - 1) * PER_PAGE < count <= page * PER_PAGE:
                    text = ' '.join(text.split())
                    folded = text.casefold().replace('ё', 'е')
                    first = min((folded.index(t) for t in terms if t in folded), default=0)
                    start = max(0, first - 55)
                    snippet = ('…' if start else '') + text[start:start+190] + ('…' if len(text) > start+190 else '')
                    results.append(dict(tree=source, kind=kind, key=key, title=title, parent=parent,
                                        snippet=snippet, url=destination(kind, key, parent)))
    # A bookmark can outlive a change in the result count. Keep the
    # original filters and return to the last existing page, not an empty
    # page that incorrectly suggests changing a perfectly valid query.
    pages = (count + PER_PAGE - 1) // PER_PAGE
    if pages and page > pages:
        return redirect(url_for('search.index', q=query, scope=scope, section=section, page=pages))
    start = (page - 1) * PER_PAGE + 1 if results else 0
    return render_template('search.html', tree=tree, results=results, query=query, scope=scope,
                           sections=SECTIONS, section=section, page=page, total=count, pages=pages,
                           start=start, end=start + len(results) - 1 if results else 0)


def live_result(tree, kind, key):
    """Recheck precisely one currently visible result, without loading its text.

    Return (exists, current_parent). A deleted/foreign/private material is
    indistinguishable from an absent result to the caller.
    """
    if kind == 'people':
        query, model = get_active_persons(tree.id), Person
    elif kind == 'articles':
        query, model = Article.query.filter_by(tree_id=tree.id), Article
    elif kind == 'documents':
        query, model = visible(tree), Document
    elif kind == 'stories':
        query, model = Story.query.filter_by(tree_id=tree.id).filter(
            ~Story.people.any() | Story.people.any((Person.tree_id == tree.id) & Person.deleted_at.is_(None))), Story
    elif kind == 'photos':
        query, model = pictures(tree), Photo
    elif kind == 'albums':
        query, model = Album.query.filter_by(tree_id=tree.id), Album
    elif kind == 'audio':
        query, model = records(tree), Memory
    elif kind == 'news':
        query, model = NewsPost.query.filter_by(tree_id=tree.id), NewsPost
    elif kind in ('moves', 'comments'):
        model = Relocation if kind == 'moves' else Comment
        row = model.query.join(Person).filter(model.id == key, Person.tree_id == tree.id,
                                             Person.deleted_at.is_(None)).with_entities(model.person_id).first()
        return (True, row[0]) if row else (False, None)
    else:
        abort(400)
    return query.filter(model.id == key).with_entities(model.id).first() is not None, None


def unavailable_result():
    # Resume the submitted search, not an arbitrary redirect target. Always
    # re-run page one because the old result set has changed.
    query = request.form.get('q', '').strip()[:160]
    section = request.form.get('section', '')
    scope = request.form.get('scope', 'current')
    return render_template('search_result_unavailable.html', tree=get_active_tree(), query=query,
                           section=section if section in SECTIONS else '',
                           scope=scope if scope in ('current', 'all') else 'current'), 409


@search_bp.post('/search/open')
@login_required
def open_result():
    tree_id = request.form.get('target_tree', type=int)
    permission = next((p for p in available_permissions() if p.tree_id == tree_id), None)
    if not permission:
        abort(403)
    key = request.form.get('key', type=int)
    kind = request.form.get('kind')
    if not key or not 0 < key < 2**63 or kind not in SECTIONS:
        abort(400)
    exists, parent = live_result(permission.tree, kind, key)
    if not exists or (kind in ('moves', 'comments') and request.form.get('parent', type=int) != parent):
        return unavailable_result()
    url = destination(kind, key, parent)
    session['active_tree_id'] = tree_id
    return redirect(url)
