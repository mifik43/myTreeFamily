"""Общий просмотр фотографий активных карточек и отметки на снимке."""
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request,
                   send_file, url_for)
from activity import log_event
from flask_login import login_required
from PIL import Image, ImageOps
from sqlalchemy.orm import joinedload, selectinload

from helpers import get_active_persons, get_active_tree, upload_folder
from models import Album, Notice, Person, Photo, PhotoInfo, PhotoTag, db
from notifications import notify_linked

gallery_bp = Blueprint('gallery', __name__, url_prefix='/tree/gallery')


@gallery_bp.errorhandler(413)
def too_large(error):
    return render_template('document_limit.html', gallery=True), 413


def pictures(tree):
    return Photo.query.join(Person).filter(Person.tree_id == tree.id, Person.deleted_at.is_(None))


def image_preview(filename, dimensions):
    if not filename or Path(filename).name != filename:
        return None
    for folder in (upload_folder(), Path(current_app.static_folder) / 'uploads'):
        path = folder / filename
        if not path.is_file() or path.is_symlink():
            continue
        try:
            with Image.open(path, formats=('JPEG', 'PNG', 'GIF')) as source:
                if source.width * source.height > 40000000:
                    return None
                source.thumbnail(dimensions)
                image = ImageOps.exif_transpose(source).convert('RGB')
                data = BytesIO()
                image.save(data, format='JPEG', quality=85)
                data.seek(0)
                return data
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return None


@gallery_bp.get('/<int:photo_id>/preview')
@login_required
def preview(photo_id):
    photo = pictures(get_active_tree()).filter(Photo.id == photo_id).first_or_404()
    size = 128 if request.args.get('size') == 'avatar' else 640
    data = image_preview(photo.filename, (size, size))
    if not data:
        abort(404)
    response = send_file(data, mimetype='image/jpeg')
    response.cache_control.no_store = True
    return response


@gallery_bp.get('')
@login_required
def index():
    tree = get_active_tree()
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name)}
    person_id = request.args.get('person', type=int)
    if person_id is not None and person_id not in people:
        abort(404)
    search = request.args.get('q', '').strip()
    query = pictures(tree).options(joinedload(Photo.info), selectinload(Photo.tags))
    albums = Album.query.filter_by(tree_id=tree.id).order_by(Album.title, Album.id).all()
    album_id = request.args.get('album', type=int)
    album = next((a for a in albums if a.id == album_id), None)
    if request.args.get('album') and not album:
        abort(404)
    if album:
        query = query.filter(Photo.albums.any(id=album.id))
    years = [y for y, in pictures(tree).with_entities(PhotoInfo.year).join(PhotoInfo, PhotoInfo.photo_id == Photo.id)
             .filter(PhotoInfo.year.isnot(None)).distinct().order_by(PhotoInfo.year.desc())]
    year = request.args.get('year', type=int)
    if year:
        query = query.filter(Photo.info.has(year=year))
    if person_id:
        query = query.filter(db.or_(Photo.person_id == person_id, Photo.tags.any(person_id=person_id)))
    photos = []
    for photo in query.order_by(Photo.id.desc()):
        values = [people[photo.person_id].full_name]
        values.extend(people[t.person_id].full_name for t in photo.tags if t.person_id in people)
        if photo.info:
            values.extend((photo.info.caption, photo.info.place, str(photo.info.year or '')))
        if search.casefold() in ' '.join(filter(None, values)).casefold():
            photos.append(photo)
    return render_template('gallery.html', tree=tree, photos=photos, search=search, people=people,
                           selected=person_id, albums=albums, album=album, years=years, year=year)


def description(photo):
    caption = request.form.get('caption', '').strip()
    place = request.form.get('place', '').strip()
    year = request.form.get('year', type=int)
    if len(caption) > 300 or len(place) > 200 or (request.form.get('year') and not 1 <= (year or 0) <= 9999):
        abort(400)
    if not photo.info:
        photo.info = PhotoInfo()
    photo.info.caption, photo.info.place, photo.info.year = caption, place, year


@gallery_bp.post('/upload')
@login_required
def upload():
    tree = get_active_tree()
    person = get_active_persons(tree.id).filter_by(id=request.form.get('person_id', type=int)).first_or_404()
    file = request.files.get('photo')
    if not file:
        abort(400)
    data = file.read(current_app.config['DOCUMENT_LIMIT'] + 1)
    if len(data) > current_app.config['DOCUMENT_LIMIT']:
        abort(413)
    try:
        with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'GIF')) as image:
            if image.width * image.height > 40000000:
                raise ValueError
            image.load()
            extension = {'JPEG': 'jpg', 'PNG': 'png', 'GIF': 'gif'}[image.format]
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        flash('Выберите снимок JPEG, PNG или GIF размером до 40 Мп.', 'warning')
        return redirect(url_for('gallery.index'))
    name = f'{uuid4().hex}.{extension}'
    photo = Photo(person_id=person.id, filename=name)
    description(photo)
    log_event(tree.id, 'files', 'Загружена фотография')
    db.session.add(photo)
    if not person.photo:
        person.photo = name
    folder = upload_folder()
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = folder / name
    output = path.open('xb')
    try:
        with output:
            output.write(data)
        db.session.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return redirect(url_for('gallery.detail', photo_id=photo.id))


@gallery_bp.route('/<int:photo_id>', methods=['GET', 'POST'])
@login_required
def detail(photo_id):
    tree = get_active_tree()
    photo = pictures(tree).filter(Photo.id == photo_id).first_or_404()
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name)}
    if request.method == 'POST':
        action = request.form.get('action')
        changed = True
        if action == 'save':
            description(photo)
        elif action in ('tag', 'remove', 'unpin'):
            pid = request.form.get('person_id', type=int)
            if pid not in people:
                abort(404)
            tag = db.session.get(PhotoTag, (photo.id, pid))
            if action == 'remove':
                changed = tag is not None
                if tag:
                    Notice.query.filter_by(photo_id=photo.id, person_id=pid).delete()
                    db.session.delete(tag)
            elif action == 'unpin':
                if tag is None:
                    abort(404)
                changed = tag.x is not None or tag.y is not None
                tag.x = tag.y = None
            else:
                # Blank coordinates mean "mark the person", not "erase their
                # position". The explicit unpin action clears a saved position.
                axes = [request.form.getlist(axis) for axis in ('x', 'y')]
                if any(len(values) > 1 for values in axes):
                    abort(400)
                has_position = any(values and values[0] for values in axes)
                x, y = (request.form.get(axis, type=float) for axis in ('x', 'y'))
                if has_position and (x is None or y is None or not (0 <= x <= 100 and 0 <= y <= 100)):
                    abort(400)
                changed = tag is None
                if not tag:
                    tag = PhotoTag(photo_id=photo.id, person_id=pid)
                    db.session.add(tag)
                    notify_linked(tree, [pid], photo_id=photo.id)
                if has_position:
                    changed = changed or (tag.x, tag.y) != (x, y)
                    tag.x, tag.y = x, y
        else:
            abort(400)
        if changed:
            log_event(tree.id, 'files', 'Изменена фотография')
            db.session.commit()
        return redirect(url_for('gallery.detail', photo_id=photo.id))
    tags = sorted((t for t in photo.tags if t.person_id in people), key=lambda t: t.person_id)
    return render_template('photo.html', tree=tree, people=people, photo=photo, tags=tags)


@gallery_bp.route('/albums/new', methods=['GET', 'POST'])
@gallery_bp.route('/albums/<int:album_id>', methods=['GET', 'POST'])
@login_required
def album_form(album_id=None):
    tree = get_active_tree()
    album = (Album.query.filter_by(tree_id=tree.id, id=album_id).first_or_404()
             if album_id is not None else Album(tree_id=tree.id))
    photos = pictures(tree).options(joinedload(Photo.info)).order_by(Photo.id.desc()).all()
    if request.method == 'POST':
        if request.form.get('action') == 'delete' and album_id:
            db.session.delete(album)
            log_event(tree.id, 'files', 'Удалён альбом')
            db.session.commit()
            flash('Альбом удалён. Снимки остались в галерее.', 'success')
            return redirect(url_for('gallery.index'))
        title = request.form.get('title', '').strip()
        if not title or len(title) > 160:
            abort(400)
        selected = set(request.form.getlist('photos'))
        if not selected <= {str(p.id) for p in photos}:
            abort(404)
        album.title = title
        # Сохраняем привязки снимков людей из корзины до восстановления или очистки.
        active = {photo.id for photo in photos}
        hidden = [photo for photo in album.photos if photo.id not in active]
        album.photos = hidden + [photo for photo in photos if str(photo.id) in selected]
        db.session.add(album)
        log_event(tree.id, 'files', 'Изменён альбом' if album_id else 'Создан альбом')
        db.session.commit()
        return redirect(url_for('gallery.index', album=album.id))
    return render_template('album.html', tree=tree, album=album, photos=photos,
                           selected={p.id for p in album.photos},
                           people={p.id: p for p in get_active_persons(tree.id)})
