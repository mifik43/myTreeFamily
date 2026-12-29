"""Аудиовоспоминания доступны участникам дерева через активную карточку."""
import json
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile
from uuid import uuid4

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, jsonify,
                   send_from_directory, url_for)
from activity import log_event
from flask_login import login_required

from helpers import get_active_persons, get_active_tree, memory_folder
from models import Memory, Person, db

memories_bp = Blueprint('memories', __name__, url_prefix='/tree/audio')
FORMATS = {
    'mp3': ('mp3', 'audio/mpeg'), 'wav': ('wav', 'audio/wav'),
    'ogg': ('ogg', 'audio/ogg'), 'matroska': ('webm', 'audio/webm'),
    'mov': ('m4a', 'audio/mp4'),
}


def inspect_recording(path):
    result = subprocess.run([
        'ffprobe', '-v', 'error', '-protocol_whitelist', 'file',
        '-format_whitelist', 'mp3,wav,ogg,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2',
        '-show_entries', 'format=format_name:stream=codec_type,codec_name',
        '-of', 'json', str(path)
    ], capture_output=True, timeout=12, check=True)
    metadata = json.loads(result.stdout)
    streams = metadata.get('streams', [])
    kind = metadata.get('format', {}).get('format_name', '').split(',')[0]
    if len(streams) != 1 or streams[0].get('codec_type') != 'audio' or kind not in FORMATS:
        raise ValueError
    if kind == 'matroska' and streams[0].get('codec_name') not in ('opus', 'vorbis'):
        raise ValueError
    return FORMATS[kind][0]


def records(tree):
    return Memory.query.join(Person).filter(Person.tree_id == tree.id, Person.deleted_at.is_(None))


def json_upload():
    return request.headers.get('Accept') == 'application/json'


def upload_error(message, status=422):
    if json_upload():
        return jsonify(saved=False, error=message), status
    flash(message, 'warning')
    return None


@memories_bp.route('', methods=['GET', 'POST'])
@login_required
def index():
    tree = get_active_tree()
    people = {p.id: p for p in get_active_persons(tree.id).order_by(Person.surname, Person.name)}
    fields = request.form if request.method == 'POST' else request.args
    selected = fields.get('person', type=int)
    if selected is not None and selected not in people:
        abort(404)
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        upload = request.files.get('recording')
        if not selected or not title or len(title) > 200 or len(description) > 4000 or not upload:
            failed = upload_error('Укажите человека, название и аудиозапись.')
            if failed is not None:
                return failed
        else:
            folder = memory_folder()
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=folder, prefix='.incoming-') as tmp:
                upload.save(tmp)
                tmp.flush()
                if tmp.tell() > current_app.config['AUDIO_LIMIT']:
                    abort(413)
                try:
                    ext = inspect_recording(tmp.name)
                except (subprocess.SubprocessError, ValueError):
                    failed = upload_error('Не удалось прочитать аудиофайл. Выберите запись без видеодорожки.')
                    if failed is not None:
                        return failed
                except OSError:
                    failed = upload_error('На сервере недоступна проверка аудио через ffprobe.', 503)
                    if failed is not None:
                        return failed
                else:
                    name = f'{uuid4().hex}.{ext}'
                    path = folder / name
                    path.hardlink_to(tmp.name)
                    try:
                        db.session.add(Memory(person_id=selected, title=title, description=description,
                                              filename=name))
                        log_event(tree.id, 'files', 'Добавлена аудиозапись', person=people[selected])
                        db.session.commit()
                    except Exception as error:
                        # A disconnected COMMIT can already have succeeded. Do
                        # not destroy a recording referenced by a persisted row,
                        # or when the database outcome cannot be established.
                        try:
                            db.session.rollback()
                            if Memory.query.filter_by(filename=name).with_entities(Memory.id).first() is None:
                                path.unlink(missing_ok=True)
                        except Exception as cleanup_error:
                            current_app.logger.warning('Аудиофайл оставлен для безопасной проверки (%s).', type(cleanup_error).__name__)
                        current_app.logger.warning('Не удалось подтвердить сохранение аудио (%s).', type(error).__name__)
                        if json_upload():
                            # No saved flag: the outcome may be unknown.
                            return jsonify(error='Сохранение не подтверждено.'), 503
                        abort(503, 'Сохранение не подтверждено. Проверьте список перед повтором.')
                    flash('Воспоминание сохранено.', 'success')
                    location = url_for('memories.index', person=selected)
                    if json_upload():
                        return jsonify(saved=True, location=location), 201
                    return redirect(location)
    query = records(tree)
    if selected:
        query = query.filter(Memory.person_id == selected)
    search = request.args.get('q', '').strip()
    items = [m for m in query.order_by(Memory.id.desc()) if search.casefold() in
             f'{m.title} {m.description} {people[m.person_id].full_name}'.casefold()]
    return render_template('memories.html', tree=tree, people=people, items=items, selected=selected, search=search)


@memories_bp.errorhandler(413)
def too_large(error):
    if json_upload():
        return jsonify(saved=False, error='Слишком большой файл. Выберите аудиофайл меньшего размера.'), 413
    return render_template('document_limit.html', audio=True), 413


@memories_bp.get('/<int:memory_id>/file')
@login_required
def file(memory_id):
    item = records(get_active_tree()).filter(Memory.id == memory_id).first_or_404()
    path = memory_folder() / item.filename
    mime = {'.' + ext: kind for ext, kind in FORMATS.values()}.get(path.suffix)
    if not mime or path.is_symlink() or path.name != item.filename:
        abort(404)
    response = send_from_directory(memory_folder(), item.filename, mimetype=mime, conditional=True,
                                   as_attachment=request.args.get('download') == '1',
                                   download_name=f'memory-{item.id}{path.suffix}')
    response.cache_control.no_store = True
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@memories_bp.post('/<int:memory_id>/delete')
@login_required
def delete(memory_id):
    tree = get_active_tree()
    item = records(tree).filter(Memory.id == memory_id).first_or_404()
    path = memory_folder() / Path(item.filename).name
    log_event(tree.id, 'files', 'Удалена аудиозапись', person=item.person)
    db.session.delete(item)
    db.session.commit()
    path.unlink(missing_ok=True)
    flash('Аудиозапись удалена.', 'success')
    return redirect(url_for('memories.index'))
