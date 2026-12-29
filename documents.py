"""Документы дерева хранятся вне каталога статики."""
from datetime import date
from io import BytesIO
from pathlib import Path
import re
from uuid import uuid4

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_from_directory, url_for)
from flask_login import current_user, login_required
from PIL import Image
from sqlalchemy.orm import selectinload
from werkzeug.exceptions import RequestEntityTooLarge

from helpers import document_folder, get_active_persons, get_active_tree, tree_role
from models import Document, DocumentText, Person, db
from activity import log_event
from recognition import recognize

documents_bp = Blueprint('documents', __name__, url_prefix='/tree/documents')
CATEGORIES = {
    'certificate': 'Свидетельства', 'military': 'Военные документы',
    'archive': 'Архивные документы', 'education': 'Образование',
    'relic': 'Семейные реликвии', 'other': 'Прочее',
}
FIELDS = {
    'source': ('Источник', 500), 'archive': ('Архив', 200), 'fund': ('Фонд', 100),
    'inventory': ('Опись', 100), 'case_number': ('Дело', 100),
}
MIMES = {'.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.png': 'image/png'}


@documents_bp.app_errorhandler(413)
def too_large(error):
    if request.endpoint != 'documents.edit':
        return error
    return render_template('document_limit.html'), 413


@documents_bp.before_request
@login_required
def restrict():
    tree = get_active_tree()
    if not tree:
        abort(403)
    if request.method == 'POST':
        if tree_role(tree) not in ('owner', 'editor'):
            abort(403)
        if request.form.get('tree_context', type=int) != tree.id:
            abort(409)


def visible(tree):
    query = Document.query.filter_by(tree_id=tree.id)
    return query if tree_role(tree) == 'owner' else query.filter_by(private=False)


@documents_bp.get('')
def index():
    tree = get_active_tree()
    people = get_active_persons(tree.id).order_by(Person.surname, Person.name).all()
    query = visible(tree).options(selectinload(Document.people), selectinload(Document.transcript))
    category = request.args.get('category', '')
    if category:
        query = query.filter_by(category=category)
    person_id = request.args.get('person', type=int)
    if person_id is not None:
        if person_id not in {p.id for p in people}:
            abort(404)
        query = query.filter(Document.people.any(id=person_id))
    search = request.args.get('q', '').strip()
    documents = []
    for doc in query.order_by(Document.created_at.desc()):
        values = [doc.title, doc.description, str(doc.date or ''), *(getattr(doc, k) for k in FIELDS)]
        if doc.transcript:
            values.append(doc.transcript.content)
        values.extend(p.full_name for p in doc.people if p.tree_id == tree.id and not p.deleted_at)
        if search.casefold() in ' '.join(filter(None, values)).casefold():
            documents.append(doc)
    return render_template('documents.html', tree=tree, documents=documents, people=people,
                           categories=CATEGORIES, fields=FIELDS, category=category,
                           person_id=person_id, search=search)


def read_file():
    upload = request.files.get('file')
    if not upload:
        raise ValueError('Выберите файл.')
    limit = current_app.config['DOCUMENT_LIMIT']
    data = upload.read(limit + 1)
    if len(data) > limit:
        abort(413)
    extension = Path(upload.filename).suffix.lower()
    if extension == '.jpeg':
        extension = '.jpg'
    if extension == '.pdf':
        trailer = re.search(rb'startxref\s+(\d{1,10})\s+%%EOF\s*$', data[-1024:])
        if (re.match(rb'%PDF-\d\.\d', data) and trailer
                and 0 < int(trailer[1]) < len(data)):
            return extension, data
    elif extension in ('.jpg', '.png'):
        try:
            with Image.open(BytesIO(data), formats=('JPEG', 'PNG')) as image:
                if image.get_format_mimetype() == MIMES[extension] and image.width * image.height <= 40000000:
                    image.verify()
                    with Image.open(BytesIO(data), formats=('JPEG', 'PNG')) as decoded:
                        decoded.load()
                    return extension, data
        except (OSError, SyntaxError, Image.DecompressionBombError, ValueError):
            pass
    raise ValueError('Проверьте формат файла. Поддерживаются PDF, JPEG и PNG до 40 Мп.')


def metadata(tree, doc):
    doc.title = request.form.get('title', '').strip()
    doc.category = request.form.get('category')
    doc.description = request.form.get('description', '').strip()
    if not 1 <= len(doc.title) <= 200 or doc.category not in CATEGORIES or len(doc.description) > 5000:
        raise ValueError('Проверьте название, категорию и описание.')
    for field, (label, length) in FIELDS.items():
        value = request.form.get(field, '').strip()
        if len(value) > length:
            raise ValueError(f'Поле «{label}» должно содержать до {length} символов.')
        setattr(doc, field, value)
    try:
        doc.date = date.fromisoformat(request.form['date']) if request.form.get('date') else None
        ids = {int(v) for v in request.form.getlist('person_ids')}
    except ValueError:
        raise ValueError('Проверьте дату и выбранных родственников.') from None
    doc.private = request.form.get('visibility') != 'tree'
    if doc.private and tree_role(tree) != 'owner':
        abort(403)
    people = get_active_persons(tree.id).filter(Person.id.in_(ids)).all()
    if len(people) != len(ids):
        abort(404)
    doc.people = people + [p for p in doc.people if p.tree_id == tree.id and p.deleted_at]


@documents_bp.route('/new', methods=['GET', 'POST'])
@documents_bp.route('/<int:doc_id>/edit', methods=['GET', 'POST'])
def edit(doc_id=None):
    tree = get_active_tree()
    if tree_role(tree) not in ('owner', 'editor'):
        abort(403)
    doc = visible(tree).filter_by(id=doc_id).first_or_404() if doc_id else Document(
        tree_id=tree.id, uploader_id=current_user.id, private=tree_role(tree) == 'owner')
    status = 200
    if request.method == 'POST':
        path = None
        try:
            with db.session.no_autoflush:
                metadata(tree, doc)
            if not doc_id:
                ext, data = read_file()
                doc.filename = uuid4().hex + ext
                folder = document_folder()
                folder.mkdir(parents=True, mode=0o700, exist_ok=True)
                with (folder / doc.filename).open('xb') as output:
                    path = folder / doc.filename
                    output.write(data)
                db.session.add(doc)
            log_event(tree.id, 'files', 'Изменён документ' if doc_id else 'Добавлен документ')
            db.session.commit()
            flash('Документ сохранён.', 'success')
            return redirect(url_for('documents.index'))
        except RequestEntityTooLarge:
            # The multipart form has already been parsed; only the individual
            # file exceeded its limit. Retain the metadata, not the file bytes.
            db.session.rollback()
            flash('Слишком большой файл. Выберите снимок или PDF меньшего размера.', 'warning')
            status = 413
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), 'warning')
        except Exception:
            db.session.rollback()
            if path:
                path.unlink(missing_ok=True)
            raise
    people = get_active_persons(tree.id).order_by(Person.surname, Person.name).all()
    role = tree_role(tree)
    if request.method == 'POST':
        # A failed validation rolls back the ORM object, not the user's draft.
        # An empty selection is intentional; never fall back to saved links
        # (or the initial person query). Restrict choices to active people.
        selected = {p.id for p in people} & set(request.form.getlist('person_ids', type=int))
        visibility = 'private' if role == 'owner' and request.form.get('visibility') != 'tree' else 'tree'
    else:
        selected = {p.id for p in doc.people} if doc_id else {request.args.get('person', type=int)}
        visibility = 'private' if role == 'owner' and doc.private else 'tree'
    return render_template('document_form.html', tree=tree, doc=doc, people=people,
                           categories=CATEGORIES, fields=FIELDS, selected=selected, visibility=visibility,
                           file_retry=request.method == 'POST' and not doc_id), status


@documents_bp.get('/<int:doc_id>/file')
def file(doc_id):
    doc = visible(get_active_tree()).filter_by(id=doc_id).first_or_404()
    ext = Path(doc.filename).suffix
    if ext not in MIMES or (document_folder() / doc.filename).is_symlink():
        abort(404)
    response = send_from_directory(document_folder(), doc.filename, mimetype=MIMES[ext],
                                   download_name=f'document-{doc.id}{ext}',
                                   as_attachment=request.args.get('download') == '1')
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'self'"
    response.cache_control.no_store = True
    return response


@documents_bp.post('/<int:doc_id>/delete')
def delete(doc_id):
    tree = get_active_tree()
    if tree_role(tree) != 'owner':
        abort(403)
    doc = visible(tree).filter_by(id=doc_id).first_or_404()
    path = document_folder() / Path(doc.filename).name
    log_event(tree.id, 'files', f'Удалён документ №{doc.id}')
    db.session.delete(doc)
    db.session.commit()
    path.unlink(missing_ok=True)
    flash('Документ удалён.', 'success')
    return redirect(url_for('documents.index'))


@documents_bp.route('/<int:doc_id>/text', methods=['GET', 'POST'])
def transcript(doc_id):
    tree = get_active_tree()
    doc = visible(tree).filter_by(id=doc_id).first_or_404()
    content = doc.transcript.content if doc.transcript else ''
    page = 1
    if request.method == 'POST':
        content = request.form.get('content', '').strip()
        action = request.form.get('action')
        if len(content) > 200000:
            abort(400)
        if action == 'recognize':
            page = request.form.get('page', type=int) or 0
            try:
                result = recognize(doc.filename, page)
                if len(result) + len(content) + 2 > 200000:
                    raise ValueError('Недостаточно места для этой страницы. Сократите текст.')
                content = (content + '\n\n' + result).strip()
                flash('Текст добавлен в конец черновика. Проверьте его и нажмите «Сохранить».', 'info')
            except ValueError as exc:
                flash(str(exc), 'warning')
        elif action == 'save':
            if content:
                if not doc.transcript:
                    doc.transcript = DocumentText()
                doc.transcript.content = content
            else:
                doc.transcript = None
            log_event(tree.id, 'files', f'Изменён текст документа №{doc.id}')
            db.session.commit()
            flash('Текст сохранён.' if content else 'Текст очищен.', 'success')
            return redirect(url_for('documents.transcript', doc_id=doc.id))
        else:
            abort(400)
    return render_template('transcript.html', tree=tree, doc=doc, content=content, page=page)
