"""Одноразовые семейные анкеты и предложенные участниками исправления."""
import json
import secrets
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from access import owned_tree
from accounts import digest
from activity import log_event
from helpers import get_active_persons, get_active_tree, tree_role
from mailing import public_url
from merges import cancel_pending, log_change
from models import FamilySubmission, Notice, Person, Tree, db, utc_now
from occasions import local_day
from person_routes import reserve_write
from privacy import can_view, set_policy
import revisions
from utils import find_duplicates, parse_date

forms_bp = Blueprint('forms', __name__)
FIELDS = {'surname': 'Фамилия', 'name': 'Имя', 'patronymic': 'Отчество',
          'maiden_name': 'Девичья фамилия', 'birth_city': 'Место рождения'}
LABELS = {**FIELDS, 'gender': 'Пол', 'birth_date': 'Дата рождения', 'extra_info': 'Биографические заметки'}


def read_answers(new, allow_notes):
    data = {}
    for key in FIELDS:
        value = request.form.get(key, '').strip()
        if value:
            if len(value) > (200 if key == 'birth_city' else 100) or not value.isprintable():
                raise ValueError(f'Проверьте поле «{FIELDS[key]}».')
            data[key] = value
    if new:
        if not data.get('surname') or not data.get('name') or request.form.get('gender') not in ('M', 'F'):
            raise ValueError('Укажите фамилию, имя и пол.')
        data['gender'] = request.form['gender']
    value = request.form.get('birth_date', '').strip()
    if value:
        year, month, day, error = parse_date(value)
        today = local_day()
        if not year or error or (year, month or 1, day or 1) > (today.year, today.month, today.day):
            raise ValueError('Проверьте дату рождения. Можно указать только год или месяц и год.')
        data['birth_date'] = [year, month, day]
    notes = request.form.get('extra_info', '').strip()
    if notes:
        if not allow_notes:
            abort(403)
        if len(notes) > 8000 or any(ord(c) < 32 and c not in '\r\n\t' for c in notes):
            raise ValueError('Проверьте текст заметок. Допускается до 8000 символов.')
        data['extra_info'] = notes
    if not data:
        raise ValueError('Заполните хотя бы одно поле.')
    return data


def apply_answers(person, answers):
    for field, value in answers.items():
        if field == 'birth_date':
            person.birth_year, person.birth_month, person.birth_day = value
            person.birth_notes = None
        else:
            setattr(person, field, value)


def differences(person, answers):
    after = Person()
    apply_answers(after, answers)
    changes = []
    for field in answers:
        if field == 'birth_date':
            original = person.date_input('birth') if person else ''
            if person and person.birth_notes:
                original = ' · '.join(filter(None, (original, person.birth_notes)))
            value = after.date_input('birth')
        else:
            original = getattr(person, field) if person else ''
            value = getattr(after, field)
            if field == 'gender':
                value = 'Мужской' if value == 'M' else 'Женский'
        if original != value:
            changes.append((LABELS[field], original, value))
    return changes


def notify_owner(item, owner_id):
    db.session.add(Notice(user_id=owner_id, tree_id=item.tree_id, kind='submissions',
                          subject='Получена анкета' if not item.author_id else 'Предложена правка',
                          body='Проверьте сведения перед сохранением в дерево.'))


@forms_bp.get('/tree/submissions')
@login_required
def index():
    tree = owned_tree()
    items = FamilySubmission.query.filter_by(tree_id=tree.id).filter(
        FamilySubmission.status.in_(('pending', 'open'))).options(
            joinedload(FamilySubmission.person), joinedload(FamilySubmission.author)
        ).order_by(FamilySubmission.id.desc()).all()
    return render_template('submissions.html', tree=tree, items=items, now=utc_now())


@forms_bp.post('/tree/submissions/link')
@login_required
def create_link():
    tree = owned_tree()
    person = None
    if request.form.get('person_id'):
        person = get_active_persons(tree.id).filter_by(id=request.form.get('person_id', type=int)).first_or_404()
    token = secrets.token_urlsafe(32)
    item = FamilySubmission(tree_id=tree.id, person=person, token_digest=digest(token),
                            status='open', expires_at=utc_now() + timedelta(days=7))
    db.session.add(item)
    log_event(tree.id, 'access', 'Создана ссылка на анкету', person=person)
    db.session.commit()
    return render_template('questionnaire_link.html', tree=tree, item=item,
                           link=public_url('forms.answer', token=token))


@forms_bp.post('/tree/submissions/<int:item_id>/revoke')
@login_required
def revoke(item_id):
    tree = owned_tree()
    if FamilySubmission.query.filter_by(id=item_id, tree_id=tree.id, status='open').update(
            dict(status='revoked', token_digest=None, resolved_at=utc_now())) != 1:
        abort(409)
    log_event(tree.id, 'access', 'Ссылка на анкету отозвана')
    db.session.commit()
    flash('Анкета отозвана.', 'success')
    return redirect(url_for('forms.index'))


@forms_bp.after_request
def questionnaire_headers(response):
    # The public URL contains a one-use bearer. Never send it in Referer,
    # including validation errors, redirects and expired/used links. The
    # owner's one-time link display stays equally private. Authenticated
    # forms have no bearer in their URLs: allow same-origin Referer there
    # so Flask-WTF's normal strict HTTPS checks can validate actual browsers.
    if request.endpoint in ('forms.answer', 'forms.thanks', 'forms.create_link'):
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'private, no-store'
    else:
        response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


@forms_bp.route('/questionnaire/<token>', methods=['GET', 'POST'])
def answer(token):
    # Не передаём по ссылке ни одного текущего значения из карточки.
    query = FamilySubmission.query.filter_by(token_digest=digest(token), status='open')
    if request.method == 'POST':
        reserve_write()
        query = query.with_for_update()
    item = query.first()
    if (not item or item.expires_at <= utc_now() or
            (item.person_id and (not item.person or item.person.is_deleted or item.person.tree_id != item.tree_id))):
        return render_template('questionnaire.html', closed=True), 410
    new = item.person_id is None
    error = None
    if request.method == 'POST':
        try:
            item.answers = read_answers(new, True)
        except ValueError as exc:
            error = str(exc)
        else:
            item.status, item.token_digest, item.submitted_at = 'pending', None, utc_now()
            notify_owner(item, db.session.get(Tree, item.tree_id).user_id)
            db.session.commit()
            return redirect(url_for('forms.thanks'), 303)
    return render_template('questionnaire.html', fields=FIELDS, new=new, error=error,
                           allow_notes=True), 400 if error else 200


@forms_bp.get('/questionnaire-sent')
def thanks():
    return render_template('questionnaire.html', sent=True)


@forms_bp.route('/person/<int:person_id>/suggest', methods=['GET', 'POST'])
@login_required
def suggest(person_id):
    tree = get_active_tree()
    if not tree or tree_role(tree) not in ('editor', 'author', 'contributor', 'viewer'):
        abort(403)
    person = get_active_persons(tree.id).filter_by(id=person_id).first_or_404()
    allow_notes = can_view(person, 'extra_info')
    error = None
    if request.method == 'POST':
        if request.form.get('tree_context', type=int) != tree.id:
            abort(409)
        try:
            answers = read_answers(False, allow_notes)
            if not differences(person, answers):
                raise ValueError('Все указанные сведения уже есть в карточке.')
        except ValueError as exc:
            error = str(exc)
        else:
            item = FamilySubmission(tree_id=tree.id, person=person, author_id=current_user.id,
                                    status='pending', submitted_at=utc_now(), answers=answers)
            db.session.add(item)
            notify_owner(item, tree.user_id)
            log_event(tree.id, 'people', 'Предложена правка', person=person)
            db.session.commit()
            flash('Правка отправлена владельцу дерева. Карточка пока не изменилась.', 'success')
            return redirect(url_for('person.person_detail', person_id=person.id))
    return render_template('suggest.html', tree=tree, person=person, fields=FIELDS, new=False,
                           allow_notes=allow_notes, error=error), 400 if error else 200


@forms_bp.route('/tree/submissions/<int:item_id>', methods=['GET', 'POST'])
@login_required
def review(item_id):
    tree = owned_tree()
    post = request.method == 'POST'
    query = FamilySubmission.query.filter_by(tree_id=tree.id, id=item_id)
    if post:
        reserve_write()
        query = query.with_for_update()
    item = query.first_or_404()
    if item.status != 'pending':
        abort(409)
    person = None
    duplicates = []
    if item.person_id:
        people = get_active_persons(tree.id).filter_by(id=item.person_id)
        person = (people.with_for_update() if post else people).first_or_404()
    else:
        data = item.answers
        duplicates = find_duplicates(data['surname'], data['name'], data.get('patronymic'),
                                     data.get('birth_date', [None])[0], tree, data.get('maiden_name'), data['gender'])
    changes = differences(person, item.answers)
    # Не затираем изменения, сделанные после открытия страницы сравнения.
    version = digest(json.dumps([item.id, revisions.snapshot(person) if person else None, item.answers],
                                sort_keys=True))
    if not post:
        return render_template('review.html', tree=tree, item=item, changes=changes,
                               version=version, duplicates=duplicates)
    action = request.form.get('action')
    if action not in ('accept', 'reject'):
        abort(400)
    if action == 'accept':
        if not changes or request.form.get('version') != version or (
                duplicates and request.form.get('confirm_duplicate') != '1'):
            flash('Проверьте актуальные значения и возможные дубликаты перед подтверждением.', 'warning')
            return render_template('review.html', tree=tree, item=item, changes=changes,
                                   version=version, duplicates=duplicates), 409
        if person:
            before, name = revisions.snapshot(person), person.full_name
            apply_answers(person, item.answers)
            if item.answers.keys() - {'extra_info'}:
                cancel_pending([person.id])
            revisions.record(person, current_user.id, before, name)
        else:
            person = Person(tree_id=tree.id)
            apply_answers(person, item.answers)
            db.session.add(person)
            db.session.flush()
            item.person = person
            if person.extra_info:
                set_policy(person.id, {'notes': []})
            log_change(person, current_user.id, 'create', after=person.full_name)
        item.status = 'accepted'
        message = 'Предложенные сведения приняты'
    else:
        item.status = 'rejected'
        message = 'Предложенные сведения отклонены'
    item.answers, item.resolved_at = None, utc_now()
    log_event(tree.id, 'people', message, person=person)
    if item.author_id:
        db.session.add(Notice(user_id=item.author_id, tree_id=tree.id, person_id=person.id,
                              kind='decision', subject=message, body=''))
    db.session.commit()
    flash(message + '.', 'success')
    if action == 'accept':
        return redirect(url_for('person.person_detail', person_id=person.id))
    return redirect(url_for('forms.index'))
