"""Общие статьи дерева и личное избранное."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from activity import log_event
from helpers import get_active_persons, get_active_tree
from merges import normalize
from models import Article, Favorite, Person, db, utc_now

library_bp = Blueprint('library', __name__, url_prefix='/tree')
TOPICS = {'family': 'Фамилии и роды', 'places': 'Места', 'traditions': 'Традиции',
          'recipes': 'Рецепты', 'objects': 'Реликвии', 'other': 'Другое'}


def favorite_people(tree):
    return get_active_persons(tree.id).join(Favorite, Favorite.person_id == Person.id).filter(
        Favorite.tree_id == tree.id, Favorite.user_id == current_user.id).order_by(
            Favorite.created_at.desc(), Person.id)


@library_bp.get('/favorites')
@login_required
def favorites():
    tree = get_active_tree()
    return render_template('favorites.html', tree=tree, people=favorite_people(tree).all())


@library_bp.post('/favorites/<int:person_id>')
@login_required
def favorite(person_id):
    tree = get_active_tree()
    get_active_persons(tree.id).filter_by(id=person_id).first_or_404()
    key = dict(user_id=current_user.id, tree_id=tree.id, person_id=person_id)
    action = request.form.get('action')
    if action == 'add':
        if not db.session.get(Favorite, key):
            db.session.add(Favorite(**key))
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                if not db.session.get(Favorite, key):
                    abort(409)
    elif action == 'remove':
        Favorite.query.filter_by(**key).delete()
        db.session.commit()
    else:
        abort(400)
    if request.form.get('back') == 'favorites':
        return redirect(url_for('library.favorites'))
    return redirect(url_for('person.person_detail', person_id=person_id))


@library_bp.get('/encyclopedia')
@login_required
def index():
    tree = get_active_tree()
    topic = request.args.get('topic', '')
    query = normalize(request.args.get('q', ''))
    entries = Article.query.filter_by(tree_id=tree.id)
    if topic:
        if topic not in TOPICS:
            abort(400)
        entries = entries.filter_by(category=topic)
    articles = [a for a in entries if query in normalize(f'{a.title} {a.body} {a.source}')]
    articles.sort(key=lambda a: normalize(a.title))
    return render_template('encyclopedia.html', tree=tree, articles=articles, topics=TOPICS, topic=topic)


@library_bp.get('/encyclopedia/<int:article_id>')
@login_required
def article(article_id):
    tree = get_active_tree()
    item = Article.query.filter_by(tree_id=tree.id, id=article_id).first_or_404()
    people = [p for p in item.people if p.tree_id == tree.id and not p.deleted_at]
    return render_template('article.html', tree=tree, item=item, topics=TOPICS, people=people)


@library_bp.route('/encyclopedia/new', methods=['GET', 'POST'])
@library_bp.route('/encyclopedia/<int:article_id>/edit', methods=['GET', 'POST'])
@login_required
def edit(article_id=None):
    tree = get_active_tree()
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name, Person.id)}
    item = (Article.query.filter_by(tree_id=tree.id, id=article_id).first_or_404()
            if article_id is not None else Article(tree_id=tree.id))
    selected = {p.id for p in item.people if p.id in people}
    if not article_id and 'person' in request.args:
        selected = {request.args.get('person', type=int)}
        if not selected <= people.keys():
            abort(404)
    if request.method == 'POST':
        try:
            selected = {int(pid) for pid in request.form.getlist('person_ids')}
        except ValueError:
            abort(400)
        if not selected <= people.keys():
            abort(404)
        title, category, body, source = (request.form.get(key, '').strip()
                                         for key in ('title', 'category', 'body', 'source'))
        if (category not in TOPICS or not 1 <= len(title) <= 200 or
                not 1 <= len(body) <= 30000 or len(source) > 500):
            flash('Проверьте заголовок, раздел, текст и источник статьи.', 'warning')
        else:
            item.title, item.category, item.body, item.source = title, category, body, source
            item.editor_id, item.updated_at = current_user.id, utc_now()
            item.people = [people[i] for i in sorted(selected)] + [
                p for p in item.people if p.tree_id == tree.id and p.deleted_at]
            db.session.add(item)
            log_event(tree.id, 'articles', ('Изменена статья · ' if article_id else 'Создана статья · ') + title)
            db.session.commit()
            return redirect(url_for('library.article', article_id=item.id))
    return render_template('article_form.html', tree=tree, item=item, topics=TOPICS,
                           people=people, selected=selected)


@library_bp.post('/encyclopedia/<int:article_id>/delete')
@login_required
def delete(article_id):
    tree = get_active_tree()
    item = Article.query.filter_by(tree_id=tree.id, id=article_id).first_or_404()
    log_event(tree.id, 'articles', f'Удалена статья №{item.id}')
    db.session.delete(item)
    db.session.commit()
    flash('Статья удалена. Карточки родственников сохранены.', 'success')
    return redirect(url_for('library.index'))
