"""Архив выбранного дерева и отдельные команды для полной копии сайта."""
from contextlib import closing
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

import click
from flask import current_app
from flask.cli import with_appcontext

from family_tools import marriages_for
from gedcom import dump_tree
from helpers import document_folder, memory_folder, upload_folder
from models import Article, Album, NewsPost, Memory, Relocation, Document, Photo, PhotoInfo, PhotoTag, Story, SiblingLink, db, utc_now


def folders():
    return {'instance/uploads': upload_folder(),
            'instance/documents': document_folder(),
            'instance/audio': memory_folder(),
            'static/uploads': Path(current_app.static_folder) / 'uploads'}


def tree_archive(tree, people):
    def fields(item):
        return {col.name: getattr(item, col.name) for col in item.__table__.columns}

    persons = []
    for person in people.values():
        data = fields(person)
        for key in ('father_id', 'mother_id'):
            if data[key] not in people:
                data[key] = None
        persons.append(data)
    marriages = marriages_for(people)
    links = SiblingLink.query.filter_by(tree_id=tree.id).filter(
        SiblingLink.person1_id.in_(people.keys()), SiblingLink.person2_id.in_(people.keys()))
    photos = [fields(photo) for photo in Photo.query.filter(Photo.person_id.in_(people.keys()))]
    photo_ids = [photo['id'] for photo in photos]
    descriptions = [fields(info) for info in PhotoInfo.query.filter(PhotoInfo.photo_id.in_(photo_ids))]
    tags = [fields(tag) for tag in PhotoTag.query.filter(
        PhotoTag.photo_id.in_(photo_ids), PhotoTag.person_id.in_(people.keys()))]
    active_photos = set(photo_ids)
    albums = [dict(fields(album), photo_ids=[p.id for p in album.photos if p.id in active_photos])
              for album in Album.query.filter_by(tree_id=tree.id)]
    news = [fields(post) for post in NewsPost.query.filter_by(tree_id=tree.id)]
    articles = [dict(fields(article), person_ids=[p.id for p in article.people if p.id in people])
                for article in Article.query.filter_by(tree_id=tree.id)]
    stories = []
    for story in Story.query.filter_by(tree_id=tree.id):
        ids = [p.id for p in story.people if p.id in people]
        if ids or not story.people:
            stories.append(dict(fields(story), person_ids=ids))
    missing = []
    output = SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
        archive.writestr('tree.ged', dump_tree(list(people.values()), marriages))
        for filename in sorted({p['filename'] for p in photos}):
            if filename and Path(filename).name == filename and '\\' not in filename:
                path = next((folder / filename for folder in (upload_folder(), folders()["static/uploads"])
                             if (folder / filename).is_file() and not (folder / filename).is_symlink()), None)
                if path:
                    archive.write(path, 'photos/' + filename)
                    continue
            missing.append(filename)
        documents, missing_documents = [], []
        for doc in Document.query.filter_by(tree_id=tree.id):
            item = fields(doc)
            item['text'] = doc.transcript.content if doc.transcript else None
            item['person_ids'] = [p.id for p in doc.people if p.id in people]
            documents.append(item)
            path = document_folder() / doc.filename
            if (path.name == doc.filename and '\\' not in doc.filename
                    and path.is_file() and not path.is_symlink()):
                archive.write(path, 'documents/' + doc.filename)
            else:
                missing_documents.append(doc.filename)
        memories, missing_audio = [], []
        for recording in Memory.query.filter(Memory.person_id.in_(people.keys())):
            memories.append(fields(recording))
            path = memory_folder() / recording.filename
            if (path.name == recording.filename and '\\' not in recording.filename
                    and path.is_file() and not path.is_symlink()):
                archive.write(path, 'audio/' + recording.filename)
            else:
                missing_audio.append(recording.filename)
        relocations = [fields(move) for move in Relocation.query.filter(Relocation.person_id.in_(people.keys()))]
        payload = dict(version=6, articles=articles, albums=albums, news=news, memories=memories, missing_audio=missing_audio, relocations=relocations,
                       documents=documents, missing_documents=missing_documents,
                       stories=stories, photo_info=descriptions, photo_tags=tags,
                       name=tree.name, persons=persons, photos=photos,
                       marriages=[fields(m) for m in marriages], links=[fields(link) for link in links],
                       missing_photos=missing)
        archive.writestr('tree.json', json.dumps(payload, ensure_ascii=False, default=str, indent=2))
    output.seek(0)
    return output


def verify(connection):
    if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise click.ClickException('Нарушена целостность SQLite.')
    connection.execute('SELECT id FROM person LIMIT 1')


@click.command()
@click.option('--automatic', is_flag=True, help='Сохранить в отдельный каталог для расписания.')
@click.option('--keep', type=click.IntRange(min=1), help='Число последних автоматических копий.')
@with_appcontext
def backup(automatic, keep):
    """Сохранить SQLite и каталоги фотографий и документов в instance/backups."""
    if db.engine.dialect.name != 'sqlite':
        raise click.ClickException('Команда рассчитана на SQLite. Для PostgreSQL используйте pg_dump.')
    root = Path(current_app.instance_path) / 'backups'
    if keep and not automatic:
        raise click.UsageError('--keep применяется только вместе с --automatic.')
    if automatic:
        root = root / 'automatic'
        if root.is_symlink():
            raise click.ClickException('Каталог автоматических копий не должен быть ссылкой.')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix_name = 'auto' if automatic else 'family'
    target = root / utc_now().strftime(prefix_name + '-%Y%m%d-%H%M%S-%f.zip')
    with TemporaryDirectory(dir=root) as tmp:
        snapshot = Path(tmp) / 'genealogy.db'
        with db.engine.connect() as source, closing(sqlite3.connect(snapshot)) as dest:
            source.connection.driver_connection.backup(dest)
            verify(dest)
        archive = Path(tmp) / 'backup.zip'
        with ZipFile(archive, 'x', compression=ZIP_DEFLATED) as output:
            output.write(snapshot, snapshot.name)
            for prefix, folder in folders().items():
                if folder.is_dir():
                    for path in folder.iterdir():
                        if path.is_file() and not path.is_symlink() and not path.name.startswith('.incoming-'):
                            output.write(path, f'{prefix}/{path.name}')
        with ZipFile(archive) as check:
            if check.testzip() is not None:
                raise click.ClickException('Ошибка проверки архива.')
        archive.chmod(0o600)
        os.link(archive, target)
    if keep:
        others = sorted(path for path in root.iterdir()
                        if path != target and re.fullmatch(r'auto-[0-9]{8}-[0-9]{6}-[0-9]{6}\.zip', path.name)
                        and not path.is_symlink() and path.is_file())
        for old in others[:max(0, len(others) + 1 - keep)]:
            old.unlink(missing_ok=True)
    click.echo(str(target))


@click.command('restore-backup')
@click.argument('archive', type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument('destination', type=click.Path(path_type=Path))
@with_appcontext
def restore_backup(archive, destination):
    """Проверить и распаковать полную копию в новый каталог."""
    if destination.exists() or destination.is_symlink():
        raise click.ClickException('Укажите новый каталог. Существующие данные не заменяются.')
    with TemporaryDirectory(dir=destination.parent) as tmp:
        root = Path(tmp)
        try:
            with ZipFile(archive) as source:
                if 'genealogy.db' not in source.namelist():
                    raise click.ClickException('В архиве отсутствует база сайта.')
                for entry in source.infolist():
                    name = entry.filename
                    if name != 'genealogy.db':
                        prefix, _, filename = name.rpartition('/')
                        if prefix not in folders() or filename in ('', '.', '..') or '\\' in filename:
                            raise click.ClickException('Недопустимый путь в архиве.')
                    path = root / name
                    path.parent.mkdir(exist_ok=True, parents=True)
                    with source.open(entry) as src, path.open('xb') as dest:
                        shutil.copyfileobj(src, dest)
            with closing(sqlite3.connect(root / 'genealogy.db')) as conn:
                verify(conn)
            root.rename(destination)
        except (BadZipFile, sqlite3.Error, OSError) as exc:
            raise click.ClickException(f'Ошибка восстановления архива. {exc}') from exc
    click.echo(f'Копия проверена и распакована в {destination}. Рабочая база не заменялась.')
