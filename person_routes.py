from pathlib import Path
from uuid import uuid4
from quality import completeness
import revisions
import edit_guard
import marriage_guard
from privacy import can_view, CONTACTS
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from flask import (Blueprint, render_template, redirect, url_for,
                   request, flash, abort, current_app, send_from_directory)
from flask_login import login_required, current_user
from activity import log_event
from models import (CardPrivacy, FamilySubmission, Article, Favorite, GraphPosition, utc_now, db, Person, Marriage, Photo, MergeRequest, SiblingLink, Tree,
                    TreePermission, AuditLog, Comment)
from merges import (compatible, cancel_pending, related_requests, merge_local,
                    share_birth_data, log_change)
from family_links import attach_parent
from mailing import notify, notify_comment
from utils import event_date, find_duplicates
from helpers import get_active_tree, get_active_persons, tree_role, upload_folder, memory_folder

person_bp = Blueprint('person', __name__)


def save_photos(person, pending_paths=None):
    for file in request.files.getlist('photos'):
        if not file or '.' not in file.filename:
            continue
        extension = file.filename.rsplit('.', 1)[1].lower()
        if extension not in {'png', 'jpg', 'jpeg', 'gif'}:
            flash('Допустимые форматы фото — PNG, JPG и GIF.', 'warning')
            continue
        folder = upload_folder()
        folder.mkdir(parents=True, exist_ok=True)
        filename = f'{uuid4().hex}.{extension}'
        path = folder / filename
        if pending_paths is not None:
            pending_paths.append(path)
        file.save(path)
        person.photos.append(Photo(filename=filename))
        if not person.photo:
            person.photo = filename


@person_bp.route('/person/add', methods=['GET', 'POST'])
@login_required
def add_person():
    tree = get_active_tree()
    if not tree:
        flash('Нет активного дерева', 'danger')
        return redirect(url_for('main.tree_detail'))

    if request.method == 'POST':
        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return render_template('add_person.html', tree=tree)

        patronymic = request.form.get('patronymic', '').strip() or None
        gender = request.form.get('gender')
        if gender not in ('M', 'F'):
            flash('Некорректный пол', 'danger')
            return render_template('add_person.html', tree=tree)

        maiden_name = request.form.get('maiden_name', '').strip() or None

        b_year, b_month, b_day, b_notes = event_date(request.form, 'birth')
        d_year, d_month, d_day, d_notes = event_date(request.form, 'death')
        birth_city = request.form.get('birth_city', '').strip()
        extra_info = request.form.get('extra_info', '').strip()
        social_ok = request.form.get('social_ok', '').strip()
        social_vk = request.form.get('social_vk', '').strip()
        social_telegram = request.form.get('social_telegram', '').strip()
        social_mail = request.form.get('social_mail', '').strip()

        duplicates = find_duplicates(surname, name, patronymic, b_year, tree, maiden_name, gender)
        if duplicates:
            return render_template('confirm_person.html', tree=tree,
                                   surname=surname, name=name, patronymic=patronymic,
                                   gender=gender, maiden_name=maiden_name,
                                   birth_year=b_year, birth_month=b_month, birth_day=b_day,
                                   birth_notes=b_notes,
                                   death_year=d_year, death_month=d_month, death_day=d_day,
                                   death_notes=d_notes,
                                   birth_city=birth_city, extra_info=extra_info,
                                   duplicates=duplicates,
                                   person_type=None, parent_id=None,
                                   second_parent_id=None, marriage_date=None)

        person = Person(
            tree_id=tree.id,
            surname=surname, name=name, patronymic=patronymic, gender=gender,
            maiden_name=maiden_name,
            birth_year=b_year, birth_month=b_month, birth_day=b_day,
            birth_notes=b_notes,
            death_year=d_year, death_month=d_month, death_day=d_day,
            death_notes=d_notes,
            birth_city=birth_city, extra_info=extra_info,
            social_ok=social_ok, social_vk=social_vk,
            social_telegram=social_telegram, social_mail=social_mail
        )
        db.session.add(person)
        db.session.flush()

        save_photos(person)
        log_change(person, current_user.id, 'create', after=person.full_name)
        db.session.commit()
        flash('Персона добавлена', 'success')
        return redirect(url_for('person.person_detail', person_id=person.id))

    return render_template('add_person.html', tree=tree)


@person_bp.route('/person/<int:person_id>')
@login_required
def person_detail(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)

    # Загружаем каждую коллекцию отдельно, чтобы браки и связи не перемножали строки.
    person = get_active_persons(tree.id).filter_by(id=person_id).options(
        selectinload(Person.marriages_as_husband).joinedload(Marriage.wife),
        selectinload(Person.marriages_as_wife).joinedload(Marriage.husband),
        selectinload(Person.sibling_links_1).joinedload(SiblingLink.person2),
        selectinload(Person.sibling_links_2).joinedload(SiblingLink.person1),
        joinedload(Person.mother).selectinload(Person.marriages_as_wife)
            .joinedload(Marriage.husband).selectinload(Person.children_father),
        joinedload(Person.father).selectinload(Person.marriages_as_husband)
            .joinedload(Marriage.wife).selectinload(Person.children_mother),
    ).first_or_404()

    children = {p for p in person.children_father + person.children_mother if person.visible_relative(p)}
    comments = Comment.query.options(joinedload(Comment.author)).filter_by(
        person_id=person.id).order_by(Comment.created_at, Comment.id).all()
    relatives = []
    if tree_role(tree) in ('owner', 'editor'):
        relatives = get_active_persons(tree.id).filter(Person.id != person.id).order_by(
            Person.surname, Person.name, Person.id).all()
    marriages = [(m, m.wife if m.husband_id == person.id else m.husband)
                 for m in person.marriages_as_husband + person.marriages_as_wife]
    direct_links = {'sibling': set(), 'godparent': set()}
    for link in person.sibling_links_1 + person.sibling_links_2:
        other = link.person2 if link.person1_id == person.id else link.person1
        if link.relation_type in direct_links and person.visible_relative(other):
            direct_links[link.relation_type].add(other)
    parents = [p for p in (person.father, person.mother) if person.visible_relative(p)]
    score = completeness({person.id: person}, {p.id for p in parents})[person.id]
    role = tree_role(tree)
    marriage_tokens = {m.id: marriage_guard.token(m, tree, role) for m, spouse in marriages
                       if role in ('owner', 'editor') and person.visible_relative(spouse)}
    return render_template('person.html', tree=tree, person=person, score=score,
                           comments=comments, relatives=relatives, marriage_tokens=marriage_tokens,
                           starred=db.session.get(Favorite, (current_user.id, tree.id, person.id)) is not None,
                           articles=Article.query.filter_by(tree_id=tree.id).filter(
                               Article.people.any(id=person.id)).order_by(Article.title).all(),
                           marriages=[(m, p) for m, p in marriages if person.visible_relative(p)],
                           direct_links=direct_links,
                           parents=parents,
                           children=children,
                           siblings=person.siblings)


@person_bp.post('/person/<int:person_id>/comments')
@login_required
def add_comment(person_id):
    tree = get_active_tree()
    person = get_active_persons(tree.id).filter_by(id=person_id).first_or_404()
    body = request.form.get('body', '').strip()
    if not body or len(body) > 4000:
        flash('Введите комментарий длиной от 1 до 4000 символов.', 'warning')
    else:
        log_event(tree.id, 'discussion', 'Добавлен комментарий', person=person)
        db.session.add(Comment(person=person, user_id=current_user.id, body=body))
        db.session.commit()
        notify_comment(tree, person, body)
    return redirect(url_for('person.person_detail', person_id=person_id, _anchor='discussion'))


@person_bp.post('/person/<int:person_id>/comments/<int:comment_id>/delete')
@login_required
def delete_comment(person_id, comment_id):
    tree = get_active_tree()
    comment = Comment.query.join(Person).filter(
        Person.tree_id == tree.id, Person.deleted_at.is_(None), Person.id == person_id,
        Comment.id == comment_id).first_or_404()
    if current_user.id not in (comment.user_id, tree.user_id):
        abort(403)
    log_event(tree.id, 'discussion', 'Удалён комментарий', person=comment.person)
    db.session.delete(comment)
    db.session.commit()
    return redirect(url_for('person.person_detail', person_id=person_id, _anchor='discussion'))


@person_bp.route('/person/<int:person_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_person(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)

    if request.method == 'GET':
        person = get_active_persons(tree_id=tree.id).filter_by(id=person_id).first_or_404()
        return render_template('add_person.html', tree=tree, person=person, edit=True, edit_token=edit_guard.token(person))

    if request.form.getlist('tree_context') != [str(tree.id)]:
        abort(409, 'Дерево изменилось. Откройте нужное дерево заново.')
    try:
        person = edit_guard.lock_person(tree, person_id)
        role = edit_guard.live_role(tree, person)
    except OperationalError as error:
        db.session.rollback()
        if edit_guard.lock_conflict(error):
            abort(409, 'Карточка сейчас занята другой правкой. Изменения не сохранены. Повторите после обновления.')
        raise
    request.environ.pop('family.card_privacy', None)
    if not edit_guard.valid_token(person, role):
        rows = edit_guard.conflict_values(person)
        response = render_template('edit_conflict.html', tree=tree, person=person, differences=rows)
        db.session.rollback()
        return response, 409

    pending_paths = []

    def discard_pending_photos():
        for path in pending_paths:
            try:
                # A disconnected COMMIT may be ambiguous. Never remove a file
                # if a persisted row references it, or if DB status is unknown.
                if Photo.query.filter_by(filename=path.name).with_entities(Photo.id).first() is None:
                    path.unlink(missing_ok=True)
            except SQLAlchemyError:
                db.session.rollback()
                current_app.logger.warning('Не удалось проверить сохранение вложения карточки.')
            except OSError:
                current_app.logger.warning('Не удалось удалить несохранённое вложение карточки.')

    def edit_form():
        db.session.rollback()
        request.environ.pop('family.card_privacy', None)
        return render_template('add_person.html', tree=tree, person=person, edit=True, edit_token=edit_guard.token(person))

    if request.method == 'POST':
        surname = request.form.get('surname', '').strip()
        name = request.form.get('name', '').strip()
        if not surname or not name:
            flash('Фамилия и Имя обязательны', 'danger')
            return edit_form()

        gender = request.form.get('gender', person.gender)
        if gender not in ('M', 'F'):
            flash('Некорректный пол', 'danger')
            return edit_form()
        before = person.full_name
        original = revisions.snapshot(person)
        previous_birth_data = (person.full_name, person.gender, person.maiden_name,
                               person.date_input('birth'), person.birth_city or '')
        person.surname = surname
        person.name = name
        person.patronymic = request.form.get('patronymic', '').strip() or None
        if gender != person.gender and (person.children_father or person.children_mother
                                        or person.marriages_as_husband or person.marriages_as_wife):
            db.session.rollback()
            flash('Сначала проверьте связи с детьми и супругами. Изменение пола нарушит эти связи.', 'warning')
            return edit_form()
        person.gender = gender
        person.maiden_name = request.form.get('maiden_name', '').strip() or None

        (person.birth_year, person.birth_month, person.birth_day,
         person.birth_notes) = event_date(request.form, 'birth')
        (person.death_year, person.death_month, person.death_day,
         person.death_notes) = event_date(request.form, 'death')
        person.birth_city = request.form.get('birth_city', '').strip()
        for field in ('extra_info', *CONTACTS):
            if field in request.form and can_view(person, field):
                setattr(person, field, request.form[field].strip())

        try:
            if previous_birth_data != (person.full_name, person.gender, person.maiden_name,
                                       person.date_input('birth'), person.birth_city):
                cancel_pending([person.id])
            save_photos(person, pending_paths)
            revisions.record(person, current_user.id, original, before)
            db.session.commit()
            flash('Данные обновлены', 'success')
        except OperationalError as error:
            db.session.rollback()
            discard_pending_photos()
            if edit_guard.lock_conflict(error):
                abort(409, 'Карточка сейчас занята другой правкой. Изменения не сохранены. Повторите после обновления.')
            current_app.logger.warning('Ошибка сохранения карточки (%s).', type(error).__name__)
            flash('Не удалось сохранить изменения.', 'danger')
            return edit_form()
        except Exception as error:
            db.session.rollback()
            discard_pending_photos()
            current_app.logger.warning('Ошибка сохранения карточки (%s).', type(error).__name__)
            flash('Не удалось сохранить изменения.', 'danger')
            return edit_form()

        return redirect(url_for('person.person_detail', person_id=person.id))

    return edit_form()


@person_bp.route('/person/<int:person_id>/delete', methods=['POST'])
@login_required
def delete_person(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)

    person = get_active_persons(tree_id=tree.id).filter_by(id=person_id).first()
    if not person:
        abort(404)

    cancel_pending([person.id])
    FamilySubmission.cancel(FamilySubmission.person_id == person.id)
    person.deleted_at = utc_now()
    log_change(person, current_user.id, 'delete', before=person.full_name)
    db.session.commit()
    flash('Персона перемещена в корзину', 'success')
    return redirect(url_for('main.tree_detail'))


@person_bp.route('/person/<int:person_id>/restore', methods=['POST'])
@login_required
def restore_person(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)

    person = db.session.get(Person, person_id)
    if not person or person.tree_id != tree.id:
        abort(404)

    if not person.is_deleted:
        flash('Персона не в корзине', 'warning')
        return redirect(url_for('person.person_detail', person_id=person.id))

    person.deleted_at = None
    log_change(person, current_user.id, 'restore', after=person.full_name)
    db.session.commit()
    flash('Персона восстановлена', 'success')
    return redirect(url_for('person.person_detail', person_id=person.id))


@person_bp.route('/person/<int:person_id>/purge', methods=['POST'])
@login_required
def purge_person(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)

    person = db.session.get(Person, person_id)
    if not person or person.tree_id != tree.id:
        abort(404)

    if not person.is_deleted or tree.user_id != current_user.id:
        abort(403)
    related_requests([person.id]).delete(synchronize_session=False)
    log_event(tree.id, 'people', f'Карточка №{person.id} удалена окончательно')
    AuditLog.query.filter_by(person_id=person.id).delete()
    SiblingLink.query.filter(db.or_(SiblingLink.person1_id == person.id,
                                    SiblingLink.person2_id == person.id)).delete()
    Marriage.query.filter(
        (Marriage.husband_id == person.id) | (Marriage.wife_id == person.id)
    ).delete()
    Person.query.filter_by(father_id=person.id).update({Person.father_id: None})
    Person.query.filter_by(mother_id=person.id).update({Person.mother_id: None})
    audio = [memory_folder() / Path(m.filename).name for m in person.memories]
    db.session.delete(person)
    db.session.commit()
    for path in audio:
        path.unlink(missing_ok=True)
    flash('Персона удалена окончательно', 'success')
    return redirect(url_for('main.trash'))


@person_bp.get('/person/<int:person_id>/photo/<int:photo_id>')
@login_required
def show_photo(person_id, photo_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    photo = Photo.query.join(Person).filter(
        Photo.id == photo_id, Person.id == person_id,
        Person.tree_id == tree.id, Person.deleted_at.is_(None)
    ).first_or_404()
    path = upload_folder()
    if not (path / Path(photo.filename).name).is_file():
        path = Path(current_app.static_folder) / 'uploads'
    response = send_from_directory(path, Path(photo.filename).name)
    response.cache_control.no_store = True
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@person_bp.route('/person/<int:person_id>/photo/<int:photo_id>/delete', methods=['POST'])
@login_required
def delete_photo(person_id, photo_id):
    tree = get_active_tree()
    if not tree:
        abort(403)

    if request.form.getlist('tree_context') != [str(tree.id)]:
        abort(409, 'Дерево изменилось. Откройте нужное дерево заново.')

    try:
        person = edit_guard.lock_person(tree, person_id)
        edit_guard.live_role(tree, person)
        photo = Photo.query.filter_by(id=photo_id, person_id=person.id).first_or_404()
        filename = photo.filename
        if person.photo == filename:
            next_photo = Photo.query.filter(Photo.person_id == person.id, Photo.id != photo.id).order_by(Photo.id).first()
            person.photo = next_photo.filename if next_photo else None
        log_event(tree.id, 'files', 'Удалена фотография', person=person)
        db.session.delete(photo)
        # Never destroy the file before this transaction is durably committed.
        db.session.commit()
    except SQLAlchemyError as error:
        db.session.rollback()
        current_app.logger.warning('Не удалось подтвердить удаление фотографии (%s).', type(error).__name__)
        if isinstance(error, OperationalError) and edit_guard.lock_conflict(error):
            abort(409, 'Карточка занята. Повторите после обновления.')
        abort(503, 'Не удалось подтвердить удаление фотографии. Проверьте карточку перед повтором.')

    # Cleanup is best effort after commit. A shared file (including legacy
    # portrait references) is retained, and an ambiguous commit never unlinks it.
    if filename and Path(filename).name == filename:
        try:
            if (not Photo.query.filter_by(filename=filename).with_entities(Photo.id).first()
                    and not Person.query.filter_by(photo=filename).with_entities(Person.id).first()):
                filepath = upload_folder() / filename
                if not filepath.exists():
                    filepath = Path(current_app.static_folder) / 'uploads' / filename
                filepath.unlink(missing_ok=True)
        except (SQLAlchemyError, OSError) as error:
            db.session.rollback()
            current_app.logger.warning('Файл удалённой фотографии сохранён для безопасной проверки (%s).', type(error).__name__)

    if request.headers.get('Accept') == 'application/json':
        return '', 204
    flash('Фото удалено', 'success')
    return redirect(url_for('person.person_detail', person_id=person_id, _anchor='materials'))


@person_bp.route('/person/merge', methods=['POST'])
@login_required
def merge_persons():
    tree = get_active_tree()
    if not tree:
        abort(403)

    primary_id = request.form.get('primary_id', type=int)
    secondary_id = request.form.get('secondary_id', type=int)
    pair = set(request.form.getlist('pair_id', type=int))
    if primary_id in pair and len(pair) == 2:
        secondary_id = (pair - {primary_id}).pop()
    if not primary_id or not secondary_id or primary_id == secondary_id:
        flash('Не указаны персоны для объединения', 'danger')
        return redirect(url_for('main.tree_detail'))

    primary, secondary = lock_pair(primary_id, secondary_id)
    if primary.tree_id != tree.id or secondary.tree_id != tree.id:
        abort(404)

    if tree.user_id != current_user.id:
        abort(403)
    try:
        merge_local(primary, secondary, current_user.id)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        flash(str(error), 'warning')
        return redirect(url_for('main.find_duplicates'))
    flash(f'Персоны объединены в {primary.full_name}', 'success')
    return redirect(url_for('person.person_detail', person_id=primary.id))


@person_bp.route('/mass_action', methods=['POST'])
@login_required
def mass_action():
    tree = get_active_tree()
    if not tree:
        abort(403)

    action = request.form.get('action')
    person_ids = set(request.form.getlist('person_ids', type=int))

    if not person_ids:
        flash('Не выбрано ни одной персоны', 'warning')
        return redirect(url_for('main.tree_detail'))

    persons = get_active_persons(tree.id).filter(Person.id.in_(person_ids)).all()
    if len(persons) != len(person_ids):
        abort(404)

    if action == 'delete':
        cancel_pending(person_ids)
        FamilySubmission.cancel(FamilySubmission.person_id.in_(person_ids))
        for p in persons:
            log_change(p, current_user.id, 'delete', before=p.full_name)
            p.deleted_at = utc_now()
        db.session.commit()
        flash(f'{len(persons)} персон перемещено в корзину', 'success')

    elif action == 'assign_parent':
        parent_id = request.form.get('parent_id', type=int)
        parent = db.session.get(Person, parent_id) if parent_id else None
        if not parent or parent.tree_id != tree.id or parent.is_deleted:
            flash('Родитель не найден', 'danger')
            return redirect(url_for('main.tree_detail'))
        try:
            for person in persons:
                old = person.father if parent.gender == 'M' else person.mother
                if old == parent:
                    continue
                attach_parent(person, parent, replace=True)
                log_change(person, current_user.id, 'relationship',
                           before=old.full_name if old else None, after=parent.full_name)
        except ValueError as error:
            db.session.rollback()
            flash(f'Связи не изменены. {error}', 'warning')
            return redirect(url_for('main.tree_detail'))
        db.session.commit()
        flash(f'Родитель назначен для {len(persons)} персон', 'success')

    elif action == 'move':
        target_tree_id = request.form.get('target_tree_id', type=int)
        target_tree = db.session.get(Tree, target_tree_id) if target_tree_id else None
        if not target_tree:
            flash('Целевое дерево не найдено', 'danger')
            return redirect(url_for('main.tree_detail'))
        perm = TreePermission.query.filter_by(
            user_id=current_user.id, tree_id=target_tree_id
        ).first()
        if not perm or perm.role not in ('owner', 'editor'):
            flash('У вас нет прав на перемещение в это дерево', 'danger')
            return redirect(url_for('main.tree_detail'))
        if tree.user_id != current_user.id:
            abort(403)
        has_discussion = Comment.query.filter(Comment.person_id.in_(person_ids)).first()
        restricted = CardPrivacy.query.filter(CardPrivacy.person_id.in_(person_ids)).first()
        submissions = FamilySubmission.query.filter(FamilySubmission.person_id.in_(person_ids),
                                                    FamilySubmission.status.in_(('open', 'pending'))).first()
        if restricted or submissions or related_requests(person_ids).first() or has_discussion or any(
            p.memories or p.relocations or p.documents or p.identity_link or p.stories or p.articles or p.photo_tags
            or any(photo.tags or photo.albums for photo in p.photos)
            or p.father_id or p.mother_id or p.children_father or p.children_mother
            or p.marriages_as_husband or p.marriages_as_wife or p.sibling_links_1 or p.sibling_links_2
            for p in persons
        ):
            flash('Нельзя перенести карточку с ограничениями приватности, анкетами, привязками, документами, связями, обсуждениями или запросами в другое дерево.', 'warning')
            return redirect(url_for('main.tree_detail'))
        Favorite.query.filter(Favorite.person_id.in_(person_ids)).delete(synchronize_session=False)
        log_event(tree.id, 'people', f'Перенесено карточек в другое дерево · {len(persons)}')
        log_event(target_tree.id, 'people', f'Получено карточек из другого дерева · {len(persons)}')
        GraphPosition.query.filter(GraphPosition.person_id.in_(person_ids)).delete(synchronize_session=False)
        for p in persons:
            p.tree_id = target_tree.id
        db.session.commit()
        flash(f'{len(persons)} персон перемещено в дерево «{target_tree.name}»', 'success')

    return redirect(url_for('main.tree_detail'))

@person_bp.route('/person/<int:person_id>/history')
@login_required
def person_history(person_id):
    tree = get_active_tree()
    if not tree:
        abort(403)
    person = db.session.get(Person, person_id)
    if not person or person.tree_id != tree.id:
        abort(404)
    if person.is_deleted and tree_role(tree) not in ('owner', 'editor'):
        abort(404)
    logs = AuditLog.query.options(joinedload(AuditLog.user), joinedload(AuditLog.revision)).filter_by(
        person_id=person.id).order_by(AuditLog.id.desc()).all()
    fields = {k: label for k, label in revisions.FIELDS.items() if can_view(person, k)}
    return render_template('person_history.html', tree=tree, person=person, logs=logs, fields=fields,
                           show_legacy=len(fields) == len(revisions.FIELDS),
                           can_undo=logs and revisions.applicable(person, logs[0]))


@person_bp.post('/person/<int:person_id>/history/<int:log_id>/undo')
@login_required
def undo_edit(person_id, log_id):
    tree = get_active_tree()
    if request.form.get('tree_context', type=int) != tree.id:
        abort(409)
    reserve_write()
    person = get_active_persons(tree.id).filter_by(id=person_id).with_for_update().first_or_404()
    latest = AuditLog.query.filter_by(person_id=person.id).order_by(AuditLog.id.desc()).first()
    if not latest or latest.id != log_id or not revisions.applicable(person, latest):
        flash('Карточка уже изменилась. Проверьте последнюю правку.', 'warning')
        return person_history(person_id), 409
    restore = latest.revision.before
    if restore['gender'] != person.gender and (person.children_father or person.children_mother
            or person.marriages_as_husband or person.marriages_as_wife):
        abort(409, 'Проверьте связи с детьми и супругами перед отменой.')
    before, name = revisions.snapshot(person), person.full_name
    for field in revisions.FIELDS:
        setattr(person, field, restore[field])
    if any(before[k] != restore[k] for k in before if k.startswith('birth_') or k in
           ('name', 'surname', 'patronymic', 'maiden_name', 'gender')):
        cancel_pending([person.id])
    revisions.record(person, current_user.id, before, name, 'undo')
    db.session.commit()
    flash('Предыдущие значения полей восстановлены.', 'success')
    return redirect(url_for('person.person_history', person_id=person.id))



def owner_tree():
    tree = get_active_tree()
    if not tree or tree.user_id != current_user.id:
        abort(403)
    return tree


def reserve_write():
    # SQLite не поддерживает FOR UPDATE. До чтения пары резервируем запись.
    connection = db.session.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')


def lock_pair(source_id, target_id):
    reserve_write()
    people = Person.query.filter(Person.id.in_([source_id, target_id])).order_by(
        Person.id).with_for_update().all()
    if len(people) != 2 or any(p.is_deleted for p in people):
        abort(404)
    by_id = {p.id: p for p in people}
    return by_id[source_id], by_id[target_id]


@person_bp.route('/merge_request/send/<int:target_person_id>/<int:source_person_id>', methods=['POST'])
@login_required
def send_merge_request(target_person_id, source_person_id):
    tree = owner_tree()
    source, target = lock_pair(source_person_id, target_person_id)
    if source.tree_id != tree.id or not target.tree.owner or target.tree.user_id == current_user.id:
        abort(403)
    if not compatible(source, target):
        abort(400)

    ids = [source.id, target.id]
    existing = MergeRequest.query.filter(
        MergeRequest.source_person_id.in_(ids), MergeRequest.target_person_id.in_(ids),
        MergeRequest.status.in_(['pending', 'accepted'])
    ).first()
    if existing:
        flash('Запрос для этой пары уже существует.', 'warning')
    else:
        db.session.add(MergeRequest(requester_id=current_user.id,
                                    source_person_id=source.id, target_person_id=target.id))
        db.session.commit()
        notify([target.tree.user_id], 'Запрос на слияние',
               f'В дереве «{target.tree.name}» появился запрос на объединение. Откройте раздел «Запросы на слияние».',
               target.tree_id, 'requests')
        flash('Запрос отправлен владельцу дерева.', 'success')
    return redirect(url_for('person.view_merge_requests'))


def incoming_requests(tree):
    return MergeRequest.query.join(Person, MergeRequest.target_person_id == Person.id).filter(
        Person.tree_id == tree.id, Person.deleted_at.is_(None),
        MergeRequest.source_person.has(Person.deleted_at.is_(None))
    )


@person_bp.app_context_processor
def navigation():
    if not current_user.is_authenticated:
        return {}
    tree = get_active_tree()
    count = 0
    if tree and tree.user_id == current_user.id:
        count = incoming_requests(tree).filter(
            MergeRequest.status == 'pending').count()
    return dict(active_tree=tree, incoming_count=count)


@person_bp.route('/merge_requests')
@login_required
def view_merge_requests():
    tree = owner_tree()
    options = (joinedload(MergeRequest.requester), joinedload(MergeRequest.source_person),
               joinedload(MergeRequest.target_person).joinedload(Person.tree).joinedload(Tree.owner))
    incoming = incoming_requests(tree).options(*options).order_by(MergeRequest.created_at.desc()).all()
    outgoing = MergeRequest.query.join(Person, MergeRequest.source_person_id == Person.id).filter(
        MergeRequest.requester_id == current_user.id, Person.tree_id == tree.id,
        Person.deleted_at.is_(None), MergeRequest.target_person.has(Person.deleted_at.is_(None))
    ).options(*options).order_by(MergeRequest.created_at.desc()).all()
    return render_template('merge_requests.html', tree=tree, incoming=incoming, outgoing=outgoing)


@person_bp.route('/merge_request/<int:request_id>/<action>', methods=['POST'])
@login_required
def handle_merge_request(request_id, action):
    tree = owner_tree()
    statuses = {'accept': 'accepted', 'reject': 'rejected', 'cancel': 'cancelled'}
    if action not in statuses:
        abort(400)
    item = db.session.get(MergeRequest, request_id)
    if not item:
        abort(404)
    source, target = lock_pair(item.source_person_id, item.target_person_id)
    if action == 'cancel':
        if source.tree_id != tree.id or item.requester_id != current_user.id:
            abort(403)
    elif target.tree_id != tree.id:
        abort(403)
    if action == 'accept' and (source.tree.user_id != item.requester_id
                               or source.tree.user_id == current_user.id
                               or not compatible(source, target)):
        abort(409)

    # Условное обновление защищает от повторного принятия и одновременного отказа.
    changed = MergeRequest.query.filter_by(id=request_id, status='pending').update(
        {'status': statuses[action], 'resolved_at': utc_now()}, synchronize_session=False)
    if changed:
        if action == 'accept':
            share_birth_data(source, target, request_id)
        db.session.commit()
        if action in ('accept', 'reject'):
            result = 'принят' if action == 'accept' else 'отклонён'
            notify([item.requester_id], 'Решение по запросу на слияние',
                   f'Ваш запрос №{request_id} {result}. Подробности в разделе «Запросы на слияние».',
                   source.tree_id, 'requests')
        flash({'accept': 'Персоны объединены. Обе карточки сохранены.',
               'reject': 'Запрос отклонён.', 'cancel': 'Запрос отозван.'}[action], 'success')
    else:
        flash('Этот запрос уже обработан.', 'warning')
    return redirect(url_for('person.view_merge_requests'))
