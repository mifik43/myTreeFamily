import io
import sqlite3
from datetime import date, timedelta
from unittest.mock import patch
from zipfile import ZipFile
import json
import re
import tempfile
import unittest
from pathlib import Path

from app import create_app
from werkzeug.security import generate_password_hash
from models import Account, Identity, AdminLog, Document, EventDelivery, utc_now
from models import (db, AuditLog, MailBatch, Marriage, MergeRequest, Person, Photo,
                    SiblingLink, Tree, TreePermission, User)


class SiteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                                   SECRET_KEY='test', WTF_CSRF_ENABLED=False,
                                   UPLOAD_FOLDER=temp.name, AUDIO_FOLDER=str(Path(temp.name) / 'audio'),
                                   DOCUMENT_FOLDER=str(Path(temp.name) / 'documents'),
                                   MAIL_SUPPRESS_SEND=True, MAIL_ADMIN_IDS=set(), SITE_ADMIN_IDS=set(),
                                   MAIL_DEFAULT_SENDER='site@example.test', PUBLIC_BASE_URL='https://family.test',
                                   YANDEX_MAPS_API_KEY=None))
        with self.app.app_context():
            self.addCleanup(db.engine.dispose)
            for i in range(1, 4):
                db.session.add(User(id=i, username=f'user{i}', password_hash='unused',
                                    is_confirmed=True, email=f'{i}@example.test'))
                db.session.flush()
                db.session.add(Tree(id=i, user_id=i, name=f'Дерево {i}'))
                db.session.flush()
                db.session.add(TreePermission(user_id=i, tree_id=i, role='owner'))
            db.session.add(TreePermission(user_id=3, tree_id=2, role='editor'))
            db.session.add_all([
                Person(id=1, tree_id=1, surname='Орлова', name='Алёна', gender='F',
                       birth_year=1960, birth_month=6, birth_day=10, extra_info='Личные записи'),
                Person(id=2, tree_id=2, surname='Сомова', maiden_name='орлова', name='Алена',
                       gender='F', birth_year=1960, birth_city='Омск', social_vk='Приватный профиль'),
                Person(id=3, tree_id=1, surname='Орлов', name='Лев', gender='M'),
            ])
            db.session.flush()
            db.session.add(Person(id=4, tree_id=1, surname='Орлов', name='Ян', gender='M',
                                  mother_id=1, father_id=3))
            db.session.add(Marriage(husband_id=3, wife_id=1))
            db.session.add(Photo(person_id=1, filename='original.jpg'))
            db.session.commit()
        self.a, self.b, self.editor = self.client(1), self.client(2), self.client(3, 2)

    def client(self, user_id, tree_id=None):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(user_id)
            session['active_tree_id'] = tree_id or user_id
        return client

    def edit_fields(self, client, person_id, data):
        path = f'/person/{person_id}/edit'
        form = client.get(path)
        self.assertEqual(form.status_code, 200)
        token = re.search(r'name="edit_token" value="([^"]+)"', form.text)[1]
        context = re.search(r'name="tree_context" value="([^"]+)"', form.text)[1]
        return client.post(path, data=dict(data, tree_context=context, edit_token=token))

    def send(self):
        result = self.a.post('/merge_request/send/2/1', follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        return result.text

    def test_owner_consent(self):
        page = self.a.get('/tree/duplicates').text
        self.assertIn('/merge_request/send/2/1', page)
        for private in ['Приватный профиль', '2@example.test', 'Омск']:
            self.assertNotIn(private, page)
        self.assertIn('Ожидает решения', self.send())
        self.send()
        self.b.post('/merge_request/send/1/2')
        incoming = self.b.get('/merge_requests').text
        self.assertNotIn('Личные записи', incoming)
        self.assertNotIn('href="/person/1"', incoming)
        self.assertIn('Принять', incoming)
        with self.app.app_context():
            self.assertEqual(MergeRequest.query.count(), 1)
            self.assertIsNone(db.session.get(Person, 1).birth_city)
        result = self.b.post('/merge_request/1/accept', follow_redirects=True)
        self.assertIn('Принят', result.text)
        self.b.post('/merge_request/1/reject')
        self.b.post('/merge_request/1/accept')
        with self.app.app_context():
            request = MergeRequest.query.one()
            self.assertEqual(request.status, 'accepted')
            self.assertIsNotNone(request.resolved_at)
            self.assertEqual(request.source_person.birth_city, 'Омск')
            self.assertEqual(request.target_person.birth_day, 10)
            self.assertIsNone(request.target_person.extra_info)
            self.assertIsNone(request.source_person.social_vk)
            self.assertEqual(Photo.query.one().person_id, 1)
            self.assertEqual(Marriage.query.one().wife_id, 1)
            self.assertEqual(db.session.get(Person, 4).mother_id, 1)
            self.assertEqual(AuditLog.query.filter_by(action='merge').count(), 2)

    def test_permission_and_match_checks(self):
        self.assertEqual(self.editor.get('/merge_requests').status_code, 403)
        self.assertEqual(self.editor.post('/merge_request/send/1/2').status_code, 403)
        self.assertEqual(self.a.post('/merge_request/send/1/2').status_code, 403)
        self.assertEqual(self.a.post('/merge_request/send/3/1').status_code, 403)
        self.assertEqual(self.a.post('/merge_request/send/2/3').status_code, 400)
        self.assertEqual(self.a.post('/tree/switch', data={'tree_id': 2}).status_code, 403)
        self.assertEqual(self.b.get('/person/1').status_code, 404)
        self.send()
        for client in (self.a, self.editor):
            self.assertEqual(client.post('/merge_request/1/accept').status_code, 403)
        self.assertEqual(self.b.post('/merge_request/1/cancel').status_code, 403)
        self.assertEqual(self.b.post('/merge_request/1/unknown').status_code, 400)

    def test_rejection_and_withdrawal(self):
        self.send()
        self.b.post('/merge_request/1/reject')
        self.assertIn('Отклонён', self.a.get('/merge_requests').text)
        self.send()
        self.a.post('/merge_request/2/cancel')
        self.b.post('/merge_request/2/accept')
        with self.app.app_context():
            self.assertEqual(db.session.get(MergeRequest, 2).status, 'cancelled')
            self.assertIsNone(db.session.get(Person, 1).birth_city)
            self.assertEqual(AuditLog.query.count(), 0)

    def test_trash_and_purge(self):
        self.send()
        self.assertEqual(self.a.post('/person/1/purge').status_code, 403)
        self.a.post('/person/1/delete')
        self.assertEqual(self.b.post('/merge_request/1/accept').status_code, 404)
        self.assertNotIn('Алёна', self.a.get('/tree?view=list').text)
        self.assertNotIn('Алёна', self.a.get('/person/4').text)
        self.a.post('/person/1/restore')
        self.assertIn('Отменён', self.a.get('/merge_requests').text)
        self.a.post('/person/1/delete')
        self.assertEqual(self.a.post('/person/1/purge').status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Person, 1))
            self.assertIsNone(db.session.get(Person, 4).mother_id)
            self.assertEqual(MergeRequest.query.count(), 0)

    def test_local_merge(self):
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Алёна', gender='F',
                                  birth_city='Омск', photo='new.jpg'))
            db.session.flush()
            db.session.add_all([
                Photo(person_id=5, filename='new.jpg'), Marriage(husband_id=3, wife_id=5),
                SiblingLink(person1_id=4, person2_id=5, tree_id=1),
                AuditLog(person_id=5, user_id=1, action='create'),
                Person(id=6, tree_id=1, surname='Орлов', name='Марк', gender='M', mother_id=5),
            ])
            db.session.commit()
        self.assertIn('Объединить карточки', self.a.get('/tree/duplicates').text)
        result = self.a.post('/person/merge', data={'primary_id': 1, 'pair_id': [1, 5]},
                             follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Person, 5))
            self.assertEqual(db.session.get(Person, 1).birth_city, 'Омск')
            self.assertEqual(db.session.get(Person, 6).mother_id, 1)
            self.assertEqual(SiblingLink.query.one().person1_id, 1)
            self.assertEqual(Photo.query.filter_by(person_id=1).count(), 2)
            self.assertEqual(Marriage.query.count(), 1)
            self.assertEqual(AuditLog.query.filter_by(person_id=1).count(), 2)

    def test_forms_and_history(self):
        data = dict(surname='Орлова', name='Вера', gender='F', birth_date_input='1984',
                    birth_city='Тула', is_dead='1', death_date_input='02.04.2021')
        self.assertEqual(self.a.post('/person/1/add_child', data=dict(data, tree_context=1)).status_code, 302)
        with self.app.app_context():
            child = Person.query.filter_by(name='Вера').one()
            self.assertEqual((child.birth_year, child.death_day, child.birth_city), (1984, 2, 'Тула'))
        data['photos'] = (io.BytesIO(b'image'), 'фото.jpg')
        self.edit_fields(self.a,4,data)
        self.assertIn('value="1984"', self.a.get('/person/4/edit').text)
        with self.a.get('/person/4/photo/2') as photo:
            self.assertEqual(photo.data, b'image')
        self.assertEqual(self.b.get('/person/4/photo/2').status_code, 404)
        self.assertIn('Обновление', self.a.get('/person/4/history').text)
        self.assertEqual(len(list(Path(self.app.config['UPLOAD_FOLDER']).glob('*.jpg'))), 1)
        result = self.a.post('/person/add', data={'gender': 'M', 'name': 'Лев', 'surname': 'Орлов'})
        self.assertIn('Использовать этого человека', result.text)
        result = self.a.post('/confirm_person', data={'action': 'use_existing', 'existing_person_id': 3})
        self.assertTrue(result.location.endswith('/person/3'))

    def test_views_and_filters(self):
        for path in ['/tree', '/tree?view=tree', '/tree?view=list', '/tree?view=tree_view',
                     '/tree/map', '/tree/import/gedcom', '/tree/export/gedcom', '/tree/export/excel',
                     '/trash', '/profile', '/marriage/add', '/person/add', '/person/1', '/person/1/edit',
                     '/person/1/add_spouse', '/person/1/add_child', '/person/1/add_godparent',
                     '/person/1/add_sibling', '/person/1/add_parent', '/person/4/add_step_parent',
                     '/static/style.css']:
            with self.subTest(path=path), self.a.get(path) as response:
                self.assertEqual(response.status_code, 200)
        self.assertIn('Орлов Ян', self.a.get('/tree?view=tree_view').text)
        data = self.a.get('/tree/data?search=АЛЕНА+Орлова&ye=1').json
        self.assertEqual([p['id'] for p in data['persons']], [1])
        self.assertNotIn('Орлов Ян', self.a.get('/tree?view=list&search=Лев').text)

    def test_compact_navigation(self):
        for path in ('/', '/tree', '/person/1', '/tree/gallery'):
            with self.subTest(path=path):
                page = self.a.get(path).text
                self.assertEqual(page.count('id="sections"'), 1)
                header, content = page.split('</nav>', 1)
                for url in ('/tree/activity', '/tree/access', '/tree/encyclopedia',
                            '/tree/documents', '/tree/check', '/tree/compare', '/merge_requests'):
                    self.assertIn(f'href="{url}"', header)
                self.assertNotIn('href="/tree/compare"', content)
        tree = self.a.get('/tree?search=Лев').text
        views = tree.split('aria-label="Вид дерева">')[1].split('</nav>')[0]
        self.assertEqual(views.count('<a '), 4)
        self.assertEqual(views.count('search='), 4)
        self.assertIn('href="/tree/export/backup?tree_context=1"', tree)
        self.assertIn('href="/tree/gallery?person=1"', self.a.get('/person/1').text)
        self.assertNotIn('id="sections"', self.app.test_client().get('/login').text)

    def test_navigation_by_role(self):
        for role in ('editor', 'viewer'):
            self.set_role(role)
            page = self.editor.get('/tree').text
            for url in ('/tree/access', '/tree/activity', '/mail', '/tree/export/backup?tree_context=2', '/admin'):
                self.assertNotIn(f'href="{url}"', page)
            for url in ('/tree/export/book?tree_context=2', '/tree/export/pdf?tree_context=2', '/marriage/add'):
                self.assertEqual(f'href="{url}"' in page, role == 'editor')
            self.assertIn('href="/tree/documents"', page)
        self.app.config.update(SITE_ADMIN_IDS={3}, MAIL_ADMIN_IDS={3})
        page = self.editor.get('/').text
        self.assertIn('href="/mail"', page)
        self.assertIn('href="/admin"', page)
        self.assertNotIn('href="/tree/access"', page)

    def test_mobile_navigation_filters_and_card_sections(self):
        table = self.a.get('/tree').text
        self.assertIn('quick-add', table)
        self.assertIn('id="exchange"', table)
        self.assertNotIn('Заполнено ·', table)
        self.assertNotIn('Ближайшая неделя', table)
        search, filters = table.split('id="advanced"', 1)
        self.assertNotIn('name="surname"', search)
        self.assertIn('name="surname"', filters)
        self.assertIn('id="advanced" class="collapse show"', self.a.get('/tree?ye=1').text)
        self.assertIn('id="advanced" class="collapse show"', self.a.get('/tree?surname=Орлов').text)
        page = self.a.get('/person/1').text
        for key in ('overview', 'family', 'biography', 'materials', 'discussion'):
            self.assertIn(f'href="#{key}"', page)
            self.assertEqual(page.count(f'id="{key}"'), 1)
        self.assertIn('Личные записи', page.split('id="biography"')[1])
        self.assertIn('/person/1/photo/1/delete', page.split('id="materials"')[1])
        self.set_role('viewer')
        viewer = self.editor.get('/tree').text
        self.assertNotIn('quick-add', viewer)
        self.assertNotIn('id="exchange"', viewer)
        self.set_role('contributor')
        self.assertIn('quick-add', self.editor.get('/tree').text)

    def test_person_relative_query_count(self):
        from sqlalchemy import event

        self.set_role('viewer')
        # При первом обращении создаются настройки аккаунта.
        self.editor.get('/tree')
        with self.app.app_context():
            engine = db.engine
            db.session.add(Person(id=5, tree_id=2, surname='Ларина', name='Анна', gender='F'))
            db.session.flush()
            db.session.get(Person, 2).mother_id = 5
            db.session.commit()
        queries = []
        counts = []

        def count_sql(*args):
            queries.append(args[2])

        event.listen(engine, 'before_cursor_execute', count_sql)
        self.addCleanup(event.remove, engine, 'before_cursor_execute', count_sql)
        for n in range(2):
            with self.app.app_context():
                spouse = Person(tree_id=2, surname='Ларин', name=f'Лев{n}', gender='M')
                sibling = Person(tree_id=2, surname='Ларина', name=f'Ира{n}', gender='F')
                stepfather = Person(tree_id=2, surname='Котов', name=f'Пётр{n}', gender='M')
                db.session.add_all([spouse, sibling, stepfather])
                db.session.flush()
                db.session.add(Marriage(husband_id=spouse.id, wife_id=2))
                db.session.add(SiblingLink(tree_id=2, person1_id=2, person2_id=sibling.id))
                db.session.add(Marriage(husband_id=stepfather.id, wife_id=5))
                db.session.add(Person(tree_id=2, surname='Котов', name=f'Ян{n}',
                                      gender='M', father_id=stepfather.id))
                db.session.commit()
            queries.clear()
            page = self.editor.get('/person/2').text
            self.assertIn(f'Ларин Лев{n}', page)
            self.assertIn(f'Ларина Ира{n}', page)
            self.assertIn(f'Котов Ян{n}', page)
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])

    def test_registration_login_and_csrf(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        client = self.app.test_client()
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get('/register').text)[1]
        credentials = dict(username='new', password='test', csrf_token=token)
        result = client.post('/register', data=dict(**credentials, email='new@example.test',
                                                    surname='Сомов', name='Пётр'), follow_redirects=True)
        self.assertIn('Отправка почты отключена', result.text)
        self.assertEqual(self.app.test_cli_runner().invoke(args=['confirm-user', 'new']).exit_code, 0)
        # Registration has ended the previous CSRF session; a fresh login form is required.
        self.assertEqual(client.post('/login', data=credentials).status_code, 400)
        credentials['csrf_token'] = client.get('/login/session').json['csrf_token']
        self.assertIn('Сомов Пётр', client.post('/login', data=credentials, follow_redirects=True).text)
        self.assertEqual(client.post('/person/add').status_code, 400)
        self.assertEqual(client.post('/tree/import/gedcom').status_code, 400)

    def test_gedcom_round_trip(self):
        with self.app.app_context():
            child = db.session.get(Person, 4)
            child.mother_id = None
            child.extra_info = 'Две\nстроки'
            db.session.commit()
        with self.a.get('/tree/export/gedcom') as result:
            self.assertTrue(result.cache_control.no_store)
            data = result.data
        preview = self.b.post('/tree/import/gedcom', data={'tree_context': 2, 'action': 'preview', 'gedcom_file': (io.BytesIO(data), 'tree.ged')})
        self.assertIn('Предварительный просмотр', preview.text)
        token = re.search(r'name="preview_token" value="([^"]+)"', preview.text)[1]
        with self.app.app_context():
            self.assertEqual(Person.query.filter_by(tree_id=2).count(), 1)
        self.b.post('/tree/import/gedcom', data={'tree_context':2, 'action':'confirm', 'confirmed':'yes',
                    'preview_token':token, 'gedcom_file': (io.BytesIO(data), 'tree.ged')})
        with self.app.app_context():
            mother = Person.query.filter_by(tree_id=2, name='Алёна').one()
            self.assertEqual(mother.birth_date_obj.isoformat(), '1960-06-10')
            child = Person.query.filter_by(tree_id=2, name='Ян').one()
            self.assertEqual(child.father.name, 'Лев')
            self.assertIsNone(child.mother_id)
            self.assertEqual(child.extra_info, 'Две\nстроки')
        response = self.b.post('/tree/import/gedcom',
                               data={'tree_context':2, 'gedcom_file': (io.BytesIO(b'invalid'), 'bad.ged')})
        self.assertIn('Не удалось прочитать', response.text)

    def test_gedcom_preview_confirmation_is_scoped_bounded_idempotent(self):
        from gedcom import MAX_GEDCOM_BYTES
        from models import GedcomImportReceipt
        raw = b'0 HEAD\n0 @I1@ INDI\n1 NAME Synthetic /Family/\n1 SEX M\n0 TRLR'
        def submit(client, tree, content=raw, **values):
            return client.post('/tree/import/gedcom', data=dict(tree_context=tree,
                gedcom_file=(io.BytesIO(content), 'synthetic.ged'), **values))
        before = 4
        preview = submit(self.b, 2)
        self.assertEqual(preview.status_code, 200)
        self.assertIn('Предварительный просмотр', preview.text)
        token = re.search(r'name="preview_token" value="([^"]+)"', preview.text)[1]
        confirmation = dict(action='confirm', preview_token=token, confirmed='yes')
        with self.app.app_context():
            self.assertEqual(Person.query.count(), before)
            self.assertEqual(GedcomImportReceipt.query.count(), 0)
        self.assertEqual(submit(self.editor, 2, **confirmation).status_code, 409)
        self.assertEqual(submit(self.b, 1, **confirmation).status_code, 409)
        self.assertEqual(submit(self.b, 2, content=raw+b'\n', **confirmation).status_code, 409)
        self.assertEqual(submit(self.b, 2, action='confirm', confirmed='yes').status_code, 409)
        self.assertEqual(submit(self.b, 2, action='confirm', preview_token=token).status_code, 400)
        self.assertEqual(submit(self.b, 2, **confirmation).status_code, 302)
        self.assertEqual(submit(self.b, 2, **confirmation).status_code, 409)
        self.assertEqual(submit(self.b, 2).status_code, 409)
        with self.app.app_context():
            self.assertEqual(Person.query.count(), before+1)
            self.assertEqual(GedcomImportReceipt.query.count(), 1)
            self.assertEqual(Person.query.filter_by(tree_id=2, surname='Family').count(), 1)
        self.assertEqual(submit(self.b, 2, content=b'x'*(MAX_GEDCOM_BYTES+1)).status_code, 413)

    def test_gedcom_additive_receipt_migration_idempotent(self):
        import runpy
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import inspect
        from models import GedcomImportReceipt
        migration=runpy.run_path(str(Path(__file__).resolve().parents[1]/'migrations/versions/51c7a2ef8d30_gedcom_receipts.py'))
        with self.app.app_context():
            with db.engine.begin() as conn:
                GedcomImportReceipt.__table__.drop(conn)
                self.assertNotIn('gedcom_import_receipt',inspect(conn).get_table_names())
                with Operations.context(MigrationContext.configure(conn)):
                    migration['upgrade']()
                    migration['upgrade']()
                self.assertIn('gedcom_import_receipt',inspect(conn).get_table_names())
            db.session.add(GedcomImportReceipt(tree_id=1,digest='0'*64,person_count=1))
            db.session.commit()
            with db.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
                migration['upgrade']()
            self.assertEqual(GedcomImportReceipt.query.count(),1)
            self.assertEqual(Person.query.count(),4)

    def test_gedcom_confirm_rechecks_grant_and_duplicate_preview(self):
        from models import GedcomImportReceipt
        raw=b'0 @I1@ INDI\n1 NAME New /Example/\n1 SEX M\n0 TRLR'
        def upload(client, **values):
            return client.post('/tree/import/gedcom',data=dict(tree_context=2,gedcom_file=(io.BytesIO(raw),'synthetic.ged'),**values))
        preview=upload(self.editor)
        token=re.search(r'name="preview_token" value="([^"]+)"',preview.text)[1]
        with self.app.app_context():
            TreePermission.query.filter_by(user_id=3,tree_id=2).one().role='viewer'
            db.session.commit()
        self.assertEqual(upload(self.editor,action='confirm',confirmed='yes',preview_token=token).status_code,403)
        preview=upload(self.b)
        token=re.search(r'name="preview_token" value="([^"]+)"',preview.text)[1]
        with self.app.app_context():
            db.session.add(Person(tree_id=2,surname='Example',name='New',gender='M'))
            db.session.commit()
        result=upload(self.b,action='confirm',confirmed='yes',preview_token=token)
        self.assertEqual(result.status_code,409)
        self.assertIn('обновлённый предпросмотр',result.text)
        with self.app.app_context():
            self.assertEqual(GedcomImportReceipt.query.count(),0)
            self.assertEqual(Person.query.filter_by(tree_id=2,surname='Example').count(),1)

    def test_gedcom_export_does_not_inject_records(self):
        from gedcom import plan_tree
        with self.app.app_context():
            person = db.session.get(Person, 1)
            person.birth_city = 'Synthetic\n0 @EVIL@ INDI'
            db.session.commit()
        result = self.a.get('/tree/export/gedcom')
        self.assertTrue(result.cache_control.no_store)
        plan = plan_tree(result.data.decode('utf-8'))
        self.assertEqual(len(plan.persons), 3)
        self.assertNotIn('@EVIL@', plan.persons)
        self.assertTrue(self.a.get('/tree/export/excel').cache_control.no_store)

    def test_gedcom_preview_rejects_lost_links_and_overlength_values(self):
        raw = b'0 @I1@ INDI\n1 NAME First /Family/\n1 SEX M\n0 TRLR'
        broken = raw.replace(b'0 TRLR', b'0 @F1@ FAM\n1 HUSB @I1@\n1 CHIL @MISSING@\n0 TRLR')
        long_name = raw.replace(b'First', b'A'*101)
        for content in (broken, long_name):
            response = self.a.post('/tree/import/gedcom', data={'tree_context':1,
                'gedcom_file':(io.BytesIO(content), 'invalid.ged')})
            self.assertEqual(response.status_code, 400)
            self.assertIn('Не удалось прочитать', response.text)
        with self.app.app_context():
            self.assertEqual(Person.query.count(), 4)

    def test_mass_actions_reject_cycles(self):
        self.a.post('/mass_action', data=dict(person_ids=[1], action='assign_parent', parent_id=4))
        with self.app.app_context():
            self.assertIsNone(db.session.get(Person, 1).father_id)
        self.a.post('/mass_action', data=dict(person_ids=[1, 4], action='delete'))
        with self.app.app_context():
            self.assertEqual(Person.query.filter(Person.deleted_at.is_not(None)).count(), 2)

    def test_registration_skips_missing_owner_ids(self):
        with self.app.app_context():
            # Имитируем базу, созданную с отключёнными внешними ключами.
            db.session.execute(db.text('PRAGMA foreign_keys=OFF'))
            db.session.add(TreePermission(user_id=4, tree_id=1, role='editor'))
            db.session.add(Tree(id=5, user_id=5, name='Без владельца'))
            db.session.commit()
            db.session.execute(db.text('PRAGMA foreign_keys=ON'))
        result = self.app.test_client().post('/register', data=dict(
            username='new', email='new@example.test', password='test', surname='Тест', name='Пётр'))
        self.assertEqual(result.status_code, 302)
        with self.app.app_context():
            user = User.query.filter_by(username='new').one()
            self.assertGreater(user.id, 5)
            self.assertEqual(len(user.tree_permissions), 1)
            self.assertEqual(user.tree_permissions[0].role, 'owner')

    def test_switch_tree_with_csrf(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        page = self.editor.get('/tree').text
        form = re.search(r'<form [^>]*action="/tree/switch".*?</form>', page, re.S)[0]
        token = re.search(r'name="csrf_token" value="([^"]+)"', form)[1]
        response = self.editor.post('/tree/switch', data=dict(tree_id=3, csrf_token=token),
                                    follow_redirects=True)
        self.assertIn('Дерево 3', response.text)
        self.assertIn('Запросы на слияние', response.text)

    def set_role(self, role):
        with self.app.app_context():
            member = TreePermission.query.filter_by(user_id=3, tree_id=2).one()
            uri = f'/tree/access/member/{member.id}'
        response = self.b.post(uri, data=dict(tree_context=2, role=role))
        self.assertEqual(response.status_code, 302)
        return uri

    def test_role_permissions_and_revocation(self):
        self.assertEqual(self.editor.get('/tree/access').status_code, 403)
        self.assertEqual(self.editor.post('/invite/generate', data=dict(tree_context=2)).status_code, 403)
        uri = self.set_role('viewer')
        self.assertIn('Только просмотр', self.editor.get('/tree').text)
        self.assertNotIn('href="/person/2/edit"', self.editor.get('/person/2').text)
        self.assertEqual(self.editor.get('/tree/export/excel').status_code, 403)
        for endpoint in ['/person/add', '/person/2/edit', '/person/2/delete',
                         '/person/2/add_child', '/person/2/comments', '/person/2/link',
                         '/marriage/add', '/mass_action', '/tree/import/gedcom',
                         '/person/merge', '/confirm_person']:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.editor.post(endpoint).status_code, 403)
        self.assertEqual(self.b.post(uri, data=dict(tree_context=2, role='owner')).status_code, 400)
        self.assertEqual(self.a.post(uri, data=dict(tree_context=1, role='editor')).status_code, 404)
        self.b.post(uri, data=dict(tree_context=2, action='revoke'))
        self.assertEqual(self.editor.post('/person/add', data=dict(
            surname='Тест', name='Саша', gender='M')).status_code, 403)
        self.assertEqual(self.editor.get('/person/2').status_code, 404)
        self.assertEqual(self.editor.post('/tree/switch', data=dict(tree_id=2)).status_code, 403)

    def test_contributor_and_author(self):
        self.set_role('contributor')
        data = dict(surname='Ветров', name='Степан', gender='M')
        self.assertEqual(self.editor.post('/person/add', data=data).status_code, 302)
        with self.app.app_context():
            pid = Person.query.filter_by(name='Степан').one().id
        path = f'/person/{pid}/edit'
        self.assertEqual(self.editor.post(path, data=data).status_code, 403)
        self.set_role('author')
        self.assertEqual(self.edit_fields(self.editor,pid,dict(**data, birth_city='Казань')).status_code, 302)
        self.assertIn('Казань', self.b.get(f'/person/{pid}').text)
        self.assertEqual(self.editor.get('/person/2/edit').status_code, 403)
        self.assertEqual(self.editor.post('/confirm_person', data=dict(
            action='use_existing', existing_person_id=pid, parent_id=2, person_type='child')).status_code, 403)
        self.assertEqual(self.editor.post(f'/person/{pid}/delete').status_code, 403)
        self.assertEqual(self.editor.post('/person/2/link', data=dict(relative_id=pid, kind='child')).status_code, 403)
        self.set_role('editor')
        self.assertEqual(self.editor.post('/person/2/link', data=dict(relative_id=pid, kind='child')).status_code, 302)
        with self.app.app_context():
            self.assertEqual(db.session.get(Person, pid).mother_id, 2)

    def invite(self, role):
        from models import Invite
        response = self.a.post('/invite/generate', data=dict(tree_context=1, role=role), follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            item = Invite.query.filter_by(tree_id=1).one()
            self.assertIn(item.token, response.text)
            return item.id, item.token

    def test_invite_existing_account_and_revocation(self):
        invite_id, token = self.invite('viewer')
        path = '/invite/' + token
        self.assertIn('Принять приглашение', self.b.get(path).text)
        self.assertIn('Только просмотр', self.b.post(path, follow_redirects=True).text)
        self.assertEqual(self.editor.post(path).status_code, 410)
        self.assertEqual(self.b.post('/person/1/delete').status_code, 403)
        invite_id, token = self.invite('editor')
        self.assertEqual(self.a.post(f'/tree/access/invite/{invite_id}/revoke', data=dict(
            tree_context=1, token=token)).status_code, 302)
        self.assertEqual(self.editor.get('/invite/' + token).status_code, 410)

    def test_invite_registration(self):
        _, token = self.invite('author')
        client = self.app.test_client()
        path = '/register?invite=' + token
        self.assertIn('Свои записи', client.get(path).text)
        data = dict(username='invited', password='test', email='new@example.test')
        self.assertEqual(client.post(path, data=data).status_code, 302)
        self.assertEqual(client.post(path, data=data).status_code, 410)
        self.app.test_cli_runner().invoke(args=['confirm-user', 'invited'])
        self.assertIn('Свои записи', client.post('/login', data=data, follow_redirects=True).text)
        with self.app.app_context():
            permission = User.query.filter_by(username='invited').one().tree_permissions
            self.assertEqual([(p.tree_id, p.role) for p in permission], [(1, 'author')])

    def test_comments_are_private_and_follow_person(self):
        from models import Comment
        self.assertEqual(self.a.post('/person/2/comments', data=dict(body='тест')).status_code, 404)
        for value in ('  ', 'a' * 4001):
            self.editor.post('/person/2/comments', data=dict(body=value))
        self.editor.post('/person/2/comments', data=dict(body='<i>Архив</i>'))
        self.assertIn('&lt;i&gt;Архив&lt;/i&gt;', self.b.get('/person/2').text)
        self.b.post('/person/2/comments', data=dict(body='Ответ'))
        self.assertEqual(self.editor.post('/person/2/comments/2/delete').status_code, 403)
        self.assertEqual(self.a.post('/person/1/comments/1/delete').status_code, 404)
        with self.app.app_context():
            self.assertEqual(Comment.query.count(), 2)
        self.b.post('/person/2/comments/1/delete')
        self.b.post('/person/2/delete')
        self.assertEqual(self.editor.post('/person/2/comments', data=dict(body='Отмена')).status_code, 404)
        self.b.post('/person/2/restore')
        self.assertIn('Ответ', self.b.get('/person/2').text)
        self.b.post('/person/2/delete')
        self.b.post('/person/2/purge')
        with self.app.app_context():
            self.assertEqual(Comment.query.count(), 0)

    def test_marriage_edit_and_removal(self):
        path = '/person/1/marriage/1'
        self.assertEqual(self.b.post(path, data=dict(tree_context=2,action='delete')).status_code, 404)
        self.assertEqual(self.a.post('/person/4/marriage/1', data=dict(tree_context=1,action='delete')).status_code, 404)
        def token():
            form = re.search(r'<form[^>]*action="/person/1/marriage/1"[^>]*>(.*?)</form>', self.a.get('/person/1').text, re.S)[1]
            return re.search(r'name="marriage_token" value="([^"]+)"', form)[1]
        result = self.a.post(path, data=dict(tree_context=1, marriage_token=token(), action='save', marriage_date='1980-05-01',
                                             divorce_date='1979-02-05'), follow_redirects=True)
        self.assertIn('раньше даты свадьбы', result.text)
        self.a.post(path, data=dict(tree_context=1, marriage_token=token(), action='save', marriage_date='1980-05-01', divorce_date='1995-02-05'))
        self.assertIn('05.02.1995', self.a.get('/person/3').text)
        chart = self.a.get('/tree?view=tree').text
        edges = json.loads(re.search(r'edges: (\[.*?\]),\n', chart)[1])
        self.assertIn('развод 05.02.1995', next(e['label'] for e in edges if e['kind'] == 'marriages'))
        with self.a.get('/tree/export/gedcom') as result:
            self.assertIn(b'1 DIV\n2 DATE 5 FEB 1995', result.data)
        self.a.post(path, data=dict(tree_context=1, marriage_token=token(), action='delete'))
        with self.app.app_context():
            self.assertEqual(Marriage.query.count(), 0)
            self.assertEqual(db.session.get(Person, 4).mother_id, 1)
            self.assertEqual(db.session.get(Person, 4).father_id, 3)

    def test_link_existing_and_prevent_cycle(self):
        self.assertEqual(self.a.post('/person/1/link', data=dict(kind='child', relative_id=2)).status_code, 404)
        self.a.post('/person/1/link', data=dict(kind='parent', relative_id=4))
        self.a.post('/person/1/link', data=dict(kind='spouse', relative_id=4))
        self.a.post('/person/3/link', data=dict(kind='parent', relative_id=1))
        self.a.post('/person/1/link', data=dict(kind='child', relative_id=1))
        self.a.post('/person/add', data=dict(name='София', surname='Тест', gender='F'))
        self.a.post('/person/1/link', data=dict(kind='child', relative_id=5))
        self.a.post('/person/3/link', data=dict(kind='spouse', relative_id=5))
        self.assertEqual(self.a.post('/person/4/remove_parent/5').status_code, 404)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Person, 1).father_id)
            self.assertIsNone(db.session.get(Person, 3).mother_id)
            self.assertEqual(db.session.get(Person, 5).mother_id, 1)
            self.assertEqual(Marriage.query.count(), 2)

    def test_cyclic_import_rolls_back(self):
        bad = b"""0 @I1@ INDI
1 NAME First /Smith/
0 @I2@ INDI
1 NAME Second /Smith/
0 @F1@ FAM
1 HUSB @I1@
1 CHIL @I2@
0 @F2@ FAM
1 HUSB @I2@
1 CHIL @I1@
0 TRLR"""
        response = self.a.post('/tree/import/gedcom', data=dict(tree_context=1, gedcom_file=(io.BytesIO(bad), 'cycle.ged')))
        self.assertIn('Не удалось прочитать', response.text)
        with self.app.app_context():
            self.assertEqual(Person.query.count(), 4)

    def test_bulk_assignment_is_atomic(self):
        self.a.post('/person/add', data=dict(surname='Тест', name='Инна', gender='F'))
        result = self.a.post('/mass_action', data=dict(
            action='assign_parent', parent_id=3, person_ids=[5, 1]), follow_redirects=True)
        self.assertIn('Нельзя назначить супруга родителем', result.text)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Person, 5).father_id)
            self.assertIsNone(db.session.get(Person, 1).father_id)

    def test_merge_keeps_discussion_and_primary_author(self):
        self.set_role('author')
        self.editor.post('/person/add', data=dict(surname='Иная', name='Нина', gender='F'))
        with self.app.app_context():
            duplicate = Person.query.filter_by(name='Нина').one()
            duplicate.surname, duplicate.name = 'Сомова', 'Алёна'
            db.session.commit()
            pid = duplicate.id
        self.editor.post(f'/person/{pid}/comments', data=dict(body='Семейный архив'))
        self.b.post('/person/merge', data=dict(primary_id=2, secondary_id=pid))
        self.assertIn('Семейный архив', self.b.get('/person/2').text)
        self.assertEqual(self.editor.get('/person/2/edit').status_code, 403)

    def test_switch_while_editing_and_lost_access(self):
        self.assertEqual(self.editor.post('/person/add', data=dict(
            tree_context=3, surname='Чужой', name='Егор', gender='M')).status_code, 409)
        with self.app.app_context():
            TreePermission.query.filter_by(user_id=3).delete()
            db.session.commit()
        # Revoking all explicit grants cannot revoke a tree that the account
        # itself owns, including trees imported without an owner grant.
        self.assertIn('Дерево 3', self.editor.get('/tree').text)
        self.assertEqual(self.editor.post('/tree/switch', data={'tree_id':2}).status_code, 403)
        self.assertEqual(self.editor.get('/person/2').status_code, 404)
        with self.app.app_context():
            db.session.get(Tree, 3).user_id = 1
            db.session.commit()
        self.assertIn('Нет доступа к дереву', self.editor.get('/tree').text)

    def mock_mail(self):
        mocked = patch('mailing.mail.connect')
        self.addCleanup(mocked.stop)
        self.app.config['MAIL_SUPPRESS_SEND'] = False
        return mocked.start().return_value.__enter__.return_value

    def preview(self, client, audience='tree', tree=2):
        data = dict(tree_context=tree, audience=audience, subject='Встреча семьи', body='Добрый день!\nЖдём вас.')
        page = client.post('/mail', data=dict(data, action='preview'))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('@example.test', page.text)
        token = re.search('name="preview" value="([^"]+)"', page.text)
        self.assertIsNotNone(token)
        return dict(data, action='send', preview=token.group(1))

    def test_owner_mail_and_preview_protection(self):
        smtp = self.mock_mail()
        self.assertEqual(self.editor.get('/mail').status_code, 403)
        data = self.preview(self.b)
        self.assertEqual(self.b.post('/mail', data=dict(data, audience='site')).status_code, 403)
        self.assertEqual(self.b.post('/mail', data=dict(data, tree_context=1)).status_code, 409)
        self.assertEqual(self.b.post('/mail', data=dict(data, preview='123')).status_code, 400)
        for changes in [dict(body='Другой текст'), dict(subject='Тема\ncc: x'), dict(audience='1')]:
            self.b.post('/mail', data=dict(data, **changes))
        smtp.send.assert_not_called()
        for _ in range(2):
            self.b.post('/mail', data=data)
        smtp.send.assert_called_once()
        message = smtp.send.call_args.args[0]
        self.assertEqual(message.recipients, ['3@example.test'])
        self.assertIn('https://family.test/profile', message.body)
        self.assertIn(data['body'], message.body)
        with self.app.app_context():
            self.assertEqual(MailBatch.query.one().accepted, 1)

    def test_site_mail_and_preferences(self):
        smtp = self.mock_mail()
        self.app.config['MAIL_ADMIN_IDS'] = {1}
        with self.app.app_context():
            db.session.add_all([User(username='bad', password_hash='x', is_confirmed=True, email='invalid'),
                                User(username='unconfirmed', password_hash='x', email='new@example.test')])
            db.session.commit()
        data = self.preview(self.a, 'site', 1)
        self.a.post('/mail', data=data)
        self.assertEqual([c.args[0].recipients for c in smtp.send.call_args_list],
                         [['2@example.test'], ['3@example.test']])
        data = self.preview(self.a, 'site', 1)
        self.b.post('/profile', data=dict(email='2@example.test', events='on'))
        self.assertIn('список получателей изменился', self.a.post('/mail', data=data).text)
        self.assertEqual(smtp.send.call_count, 2)
        self.a.post('/mail', data=self.preview(self.a, 'site', 1))
        self.assertEqual(smtp.send.call_count, 3)
        self.assertEqual(smtp.send.call_args.args[0].recipients, ['3@example.test'])

    def test_disabled_mail_and_address_change(self):
        data = self.preview(self.b, '3')
        self.assertIn('Отправка почты отключена', self.b.post('/mail', data=data).text)
        self.assertNotEqual(self.app.test_cli_runner().invoke(args=['mailing', 'test', 't@example.test']).exit_code, 0)
        smtp = self.mock_mail()
        self.editor.post('/profile', data=dict(email='new@example.test', announcements='on'))
        msg = smtp.send.call_args.args[0]
        self.assertEqual(msg.recipients, ['new@example.test'])
        path = re.search('/confirm-address/[-_a-zA-Z0-9]+', msg.body).group(0)
        with self.app.app_context():
            self.assertEqual(db.session.get(User, 3).email, '3@example.test')
        self.editor.get(path)
        self.assertIn('Ссылка больше не действует', self.editor.get(path, follow_redirects=True).text)
        with self.app.app_context():
            self.assertEqual(db.session.get(User, 3).email, 'new@example.test')
        self.assertIn('список получателей изменился', self.b.post('/mail', data=data).text)
        smtp.send.assert_called_once()

    def test_notifications_and_mail_error(self):
        smtp = self.mock_mail()
        self.editor.post('/person/2/comments', data=dict(body='Семейная тайна'))
        message = smtp.send.call_args.args[0]
        self.assertEqual(message.recipients, ['2@example.test'])
        self.assertNotIn('Семейная тайна', message.body)
        self.send()
        self.assertEqual(smtp.send.call_args.args[0].subject, 'Запрос на слияние')
        self.b.post('/merge_request/1/reject')
        self.assertEqual(smtp.send.call_args.args[0].recipients, ['1@example.test'])
        self.b.post('/profile', data=dict(email='2@example.test', announcements='on'))
        self.editor.post('/person/2/comments', data=dict(body='Дополнение'))
        self.assertEqual(smtp.send.call_count, 3)
        smtp.send.side_effect = TimeoutError()
        with self.assertLogs(self.app.logger, level='ERROR'):
            self.b.post('/person/2/comments', data=dict(body='Почта недоступна'))
            self.b.post('/mail', data=self.preview(self.b))
        self.assertIn('Почта недоступна', self.b.get('/person/2').text)
        with self.app.app_context():
            self.assertEqual(MailBatch.query.one().accepted, 0)

    def test_join_notification_only_after_confirmation(self):
        smtp = self.mock_mail()
        _, token = self.invite('viewer')
        guest = self.app.test_client()
        guest.post('/register?invite=' + token, data=dict(username='new', email='new@example.test', password='test'),
                   headers={'Host': 'other.test'})
        smtp.send.assert_called_once()
        message = smtp.send.call_args.args[0]
        self.assertIn('https://family.test/confirm/', message.body)
        guest.post('/resend-confirmation', data=dict(email='new@example.test'))
        smtp.send.assert_called_once()
        path = re.search('/confirm/[-_a-zA-Z0-9]+', message.body).group(0)
        guest.get(path)
        guest.get(path)
        self.assertEqual(smtp.send.call_count, 2)
        self.assertEqual(smtp.send.call_args.args[0].recipients, ['1@example.test'])
        self.assertEqual(smtp.send.call_args.args[0].subject, 'Новый участник дерева')

    def test_calendar_and_kinship(self):
        with self.app.app_context():
            m = Marriage.query.one()
            m.marriage_date, m.divorce_date = date(1984, 2, 29), date(1994, 7, 1)
            p = db.session.get(Person, 1)
            p.death_year, p.death_month, p.death_day = 2000, 7, 4
            db.session.add(Person(tree_id=1, gender='F', name='Анна', surname='Орлова', father_id=4))
            db.session.commit()
        self.assertIn('28.02', self.a.get('/tree/calendar?year=1991&month=2').text)
        self.assertIn('День памяти', self.a.get('/tree/calendar?year=2026').text)
        self.assertNotIn('Годовщина свадьбы', self.a.get('/tree/calendar?year=2000').text)
        self.assertNotIn('Дата рождения', self.a.get('/tree/calendar?year=2026&month=7').text)
        self.assertEqual(self.a.get('/tree/calendar?month=13').status_code, 400)
        for first, second, relation in [(4, 1, 'мать'), (1, 5, 'внучка'), (5, 1, 'бабушка'), (3, 1, 'бывшая жена')]:
            page = self.a.get(f'/tree/kinship?first={first}&second={second}').text
            self.assertIn('— ' + relation, page)
            if second == 5:
                self.assertIn('Степень кровного родства · 2', page)
        self.assertEqual(self.a.get('/tree/kinship?first=1&second=2').status_code, 404)
        self.set_role('viewer')
        self.assertEqual(self.editor.get('/tree/calendar').status_code, 200)
        self.assertEqual(self.editor.get('/tree/kinship').status_code, 200)

    def test_pdf_and_owner_archive(self):
        for suffix in ['', '?start=1']:
            pdf = self.a.get('/tree/export/pdf' + suffix)
            self.assertTrue(pdf.data.startswith(b'%PDF-'))
            self.assertTrue(pdf.cache_control.no_store)
            pdf.close()
        self.assertEqual(self.a.get('/tree/export/pdf?start=2').status_code, 404)
        self.assertEqual(self.editor.get('/tree/export/backup').status_code, 403)
        self.set_role('viewer')
        self.assertEqual(self.editor.get('/tree/export/pdf').status_code, 403)
        uploads = Path(self.app.config['UPLOAD_FOLDER'])
        (uploads / 'original.jpg').write_bytes(b'test photo')
        (uploads / 'private.jpg').write_bytes(b'other')
        with self.app.app_context():
            db.session.add_all([Photo(filename='private.jpg', person_id=2), Photo(filename='lost.jpg', person_id=1)])
            db.session.commit()
        with self.a.get('/tree/export/backup') as r:
            self.assertTrue(r.cache_control.no_store)
            with ZipFile(io.BytesIO(r.data)) as archive:
                self.assertEqual(set(archive.namelist()), {'tree.json', 'tree.ged', 'photos/original.jpg'})
                content = json.loads(archive.read('tree.json'))
                self.assertEqual(content['missing_photos'], ['lost.jpg'])
                self.assertEqual({p['id'] for p in content['persons']}, {1, 3, 4})
                self.assertEqual(archive.read('photos/original.jpg'), b'test photo')
                self.assertNotIn('Сомова', archive.read('tree.ged').decode())

    def test_backup_restore_in_new_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.app.instance_path = tmp
            self.app.static_folder = str(root / 'static')
            (Path(self.app.config['UPLOAD_FOLDER']) / 'photo.jpg').write_bytes(b'photo')
            runner = self.app.test_cli_runner()
            result = runner.invoke(args=['backup'])
            self.assertEqual(result.exit_code, 0, result.exception)
            archive = result.output.strip()
            self.assertEqual(Path(archive).stat().st_mode & 0o777, 0o600)
            target = root / 'restored'
            args = ['restore-backup', archive, str(target)]
            result = runner.invoke(args=args)
            self.assertEqual(result.exit_code, 0, result.exception)
            self.assertNotEqual(runner.invoke(args=args).exit_code, 0)
            self.assertEqual((target / 'instance/uploads/photo.jpg').read_bytes(), b'photo')
            db_copy = sqlite3.connect(target / 'genealogy.db')
            try:
                self.assertEqual(db_copy.execute('SELECT count(*) FROM person').fetchone()[0], 4)
            finally:
                db_copy.close()
            with ZipFile(archive, 'a') as z:
                z.writestr('../outside', 'x')
            self.assertNotEqual(runner.invoke(args=['restore-backup', archive, str(root / 'new')]).exit_code, 0)
            self.assertFalse((root / 'outside').exists())

    def test_mention_only_notifies_member_once_and_checks_access(self):
        smtp = self.mock_mail()
        self.b.post('/person/2/comments', data=dict(body='@user3, @user1, вопрос для @user3 и @user2'))
        smtp.send.assert_called_once()
        message = smtp.send.call_args.args[0]
        self.assertEqual(message.subject, 'Вас упомянули в обсуждении')
        self.assertEqual(message.recipients, ['3@example.test'])
        link = '/mail/event/2/2'
        self.assertIn('https://family.test' + link, message.body)
        self.assertEqual(self.a.get(link).status_code, 403)
        self.assertEqual(self.editor.get(link).location, '/person/2#discussion')
        other = self.client(3, 3)
        self.assertIn('Переключиться и открыть', other.get(link).text)
        self.assertIn('Дерево 3', other.get('/tree').text)
        self.assertEqual(other.post(link).location, '/person/2#discussion')
        self.assertEqual(other.get('/mail/event/2/requests').status_code, 403)
        self.editor.post('/profile', data=dict(email='3@example.test', announcements='on'))
        self.b.post('/person/2/comments', data=dict(body='@user3, спасибо!'))
        smtp.send.assert_called_once()

    def verified(self, uid, **preferences):
        with self.app.app_context():
            user = db.session.get(User, uid)
            user.account = Account(verified_email=user.email, **preferences)
            db.session.commit()

    def test_password_reset_email_and_sessions(self):
        smtp = self.mock_mail()
        guest = self.app.test_client()
        address = dict(email='1@example.test')
        guest.post('/forgot-password', data=address)
        smtp.send.assert_not_called()
        self.a.post('/profile', data=dict(**address, verify=1))
        verify = re.search('/confirm-address/[-_a-zA-Z0-9]+', smtp.send.call_args.args[0].body)[0]
        self.a.get(verify)
        smtp.reset_mock()
        guest.post('/forgot-password', data=address)
        guest.post('/forgot-password', data=address)
        smtp.send.assert_called_once()
        link = re.search('/reset-password/[-_a-zA-Z0-9]+', smtp.send.call_args.args[0].body)[0]
        self.assertEqual(guest.get(link).status_code, 200)
        self.assertEqual(guest.post(link, data={'password': 'short'}).status_code, 200)
        password = 'My-new-password'
        data = dict(password=password, repeat=password)
        self.assertEqual(guest.post(link, data=data).status_code, 302)
        self.assertEqual(guest.post(link, data=data).status_code, 410)
        self.assertEqual(self.a.get('/profile').status_code, 302)
        self.assertEqual(smtp.send.call_count, 2)
        guest.post('/login', data=dict(username='user1', password=password))
        self.assertEqual(guest.get('/profile').status_code, 200)

    def test_expired_password_link_and_change(self):
        self.verified(1)
        smtp = self.mock_mail()
        other = self.client(1)
        other.post('/forgot-password', data=dict(email='1@example.test'))
        link = re.search('/reset-password/[-_a-zA-Z0-9]+', smtp.send.call_args.args[0].body)[0]
        with self.app.app_context():
            db.session.get(Account, 1).reset_sent = utc_now() - timedelta(minutes=31)
            db.session.get(User, 1).password_hash = generate_password_hash('old')
            db.session.commit()
        self.assertEqual(other.get(link).status_code, 410)
        data = dict(password='1234567890', repeat='1234567890')
        self.assertEqual(other.post('/profile/password', data=data).status_code, 200)
        self.assertEqual(other.post('/profile/password', data=dict(data, current='old')).status_code, 302)
        self.assertEqual(self.a.get('/tree').status_code, 302)

    def test_admin_permissions_block_and_unblock(self):
        self.app.config.update(SITE_ADMIN_IDS={1}, MAIL_ADMIN_IDS={2})
        self.assertEqual(self.b.get('/admin').status_code, 403)
        self.assertEqual(self.b.post('/admin/users/1', data=dict(action='block')).status_code, 403)
        self.assertEqual(self.a.post('/admin/users/1', data=dict(action='block')).status_code, 403)
        self.assertIn('user2', self.a.get('/admin?q=USER2').text)
        self.assertIn('Дерево 2', self.a.get('/admin/users/2').text)
        with self.app.app_context():
            db.session.get(User, 2).password_hash = generate_password_hash('old')
            db.session.commit()
        self.a.post('/admin/users/2', data=dict(action='block'))
        self.assertEqual(self.b.get('/tree').status_code, 302)
        self.assertEqual(self.b.post('/login', data=dict(username='user2', password='old')).status_code, 200)
        self.a.post('/admin/users/2', data=dict(action='unblock'))
        self.assertEqual(self.b.get('/tree').status_code, 302)
        self.b.post('/login', data=dict(username='user2', password='old'))
        self.assertEqual(self.b.get('/tree').status_code, 200)
        with self.app.app_context():
            self.assertEqual(AdminLog.query.count(), 2)

    def test_admin_mail_and_ownership(self):
        self.app.config.update(SITE_ADMIN_IDS={1})
        self.verified(2)
        smtp = self.mock_mail()
        self.a.post('/admin/users/2', data=dict(action='reset'))
        smtp.send.assert_called_once()
        self.assertEqual(smtp.send.call_args.args[0].recipients, ['2@example.test'])
        link = '/admin/users/2/transfer/2'
        self.assertEqual(self.editor.post(link).status_code, 403)
        self.a.post(link, data=dict(username='user1', confirm='yes'))
        self.assertEqual(self.b.get('/tree/access').status_code, 200)
        self.a.post(link, data=dict(username='user3', confirm='yes'))
        self.assertEqual(self.b.get('/tree/access').status_code, 403)
        self.assertEqual(self.editor.get('/tree/access').status_code, 200)

    def test_identity_rights_and_revocation(self):
        uri = self.set_role('viewer')
        self.assertEqual(self.editor.post('/profile/person', data=dict(tree_context=2, person_id=1)).status_code, 404)
        self.editor.post('/profile/person', data=dict(tree_context=2, person_id=2))
        page = self.b.post('/profile/person', data=dict(tree_context=2, person_id=2), follow_redirects=True)
        self.assertIn('уже занята', page.text)
        self.assertIn('Снять привязку', self.b.get('/tree/access').text)
        self.b.post(uri, data=dict(tree_context=2, action='revoke'))
        with self.app.app_context():
            self.assertEqual(Identity.query.count(), 0)

    @patch('occasions.local_day', return_value=date(2027, 1, 1))
    def test_scheduled_mail(self, _day):
        self.verified(2, greetings=True)
        self.verified(3, today=True)
        smtp = self.mock_mail()
        with self.app.app_context():
            p = db.session.get(Person, 2)
            p.birth_month = p.birth_day = 1
            db.session.commit()
        self.b.post('/profile/person', data=dict(tree_context=2, person_id=2))
        self.b.post('/tree/greetings', data=dict(tree_context=2, birthday='Ура, {имя}!', anniversary='Поздравляем!'))
        self.assertEqual(self.editor.get('/tree/greetings').status_code, 403)
        runner = self.app.test_cli_runner()
        cmd = ['occasions', 'send']
        preview = runner.invoke(args=cmd + ['--dry-run'])
        self.assertEqual(preview.exit_code, 0, preview.exception)
        self.assertIn('Запланировано · 2', preview.output)
        smtp.send.assert_not_called()
        for _ in range(2):
            sent = runner.invoke(args=cmd)
            self.assertEqual(sent.exit_code, 0, sent.exception)
        self.assertEqual(smtp.send.call_count, 2)
        messages = {m.args[0].recipients[0]: m.args[0].body for m in smtp.send.call_args_list}
        self.assertIn('Ура, Алена!', messages['2@example.test'])
        self.assertIn('День рождения', messages['3@example.test'])
        with self.app.app_context():
            self.assertEqual(EventDelivery.query.count(), 2)

    def test_calendar_boundaries_and_subscription(self):
        from occasions import messages
        self.verified(1)
        self.a.post('/profile', data=dict(email='1@example.test', calendar_settings=1,
                                         tomorrow=1, week=1, memorials=1, anniversaries=1))
        with self.app.app_context(), self.app.test_request_context():
            tree = db.session.get(Tree, 1)
            p = db.session.get(Person, 1)
            p.birth_day = p.birth_month = 1
            Marriage.query.one().marriage_date = date(1990, 2, 28)
            db.session.commit()
            self.assertEqual(len(list(messages(tree, date(2026, 12, 25)))), 1)
            self.assertEqual(len(list(messages(tree, date(2026, 12, 31)))), 1)
            self.assertIn('Годовщина', list(messages(tree, date(2027, 2, 28)))[0][2])
            p.death_year, p.death_month, p.death_day = 2020, 2, 29
            db.session.commit()
            self.assertEqual(list(messages(tree, date(2026, 12, 31))), [])
            self.assertIn('День памяти', list(messages(tree, date(2027, 2, 28)))[0][2])

    def document(self, client, tree, people, visibility='tree', data=None):
        if data is None:
            from reportlab.pdfgen.canvas import Canvas
            output = io.BytesIO()
            pdf = Canvas(output)
            pdf.drawString(10, 10, 'Document')
            pdf.save()
            data = output.getvalue()
        return client.post('/tree/documents/new', data=dict(
            tree_context=tree, title='Семейная грамота', category='education', person_ids=people,
            visibility=visibility, source='Городской архив', date='1980-04-04',
            file=(io.BytesIO(data), 'грамота.pdf')))

    def test_document_access_and_search(self):
        self.assertEqual(self.document(self.b, 2, [1]).status_code, 404)
        self.assertEqual(self.document(self.editor, 2, [2], 'private').status_code, 403)
        self.assertEqual(self.document(self.b, 2, [2], 'private').status_code, 302)
        self.assertNotIn('грамота', self.editor.get('/tree/documents').text)
        link = '/tree/documents/1/file'
        self.assertEqual(self.editor.get(link).status_code, 404)
        self.assertEqual(self.a.get(link).status_code, 404)
        with self.b.get(link) as r:
            self.assertTrue(r.cache_control.no_store)
            self.assertEqual(r.mimetype, 'application/pdf')
        self.b.post('/tree/documents/1/edit', data=dict(tree_context=2, title='Диплом',
                    visibility='tree', category='education', person_ids=2))
        self.set_role('viewer')
        self.assertIn('Диплом', self.editor.get('/tree/documents?q=ДИПЛОМ&person=2').text)
        self.assertNotIn('Диплом', self.editor.get('/tree/documents?category=archive').text)
        self.assertEqual(self.document(self.editor, 2, [2]).status_code, 403)
        with self.editor.get(link + '?download=1') as r:
            self.assertIn('attachment', r.headers['Content-Disposition'])
        self.b.post('/tree/documents/1/delete', data=dict(tree_context=2))
        self.assertEqual(self.editor.get(link).status_code, 404)
        self.assertEqual(list(Path(self.app.config['DOCUMENT_FOLDER']).iterdir()), [])

    def test_document_validation_and_backups(self):
        self.assertIn('Проверьте формат', self.document(self.a, 1, [1], data=b'<html>').text)
        self.app.config['DOCUMENT_LIMIT'] = 25
        self.assertEqual(self.document(self.a, 1, [1], data=b'x'*26).status_code, 413)
        self.app.config['DOCUMENT_LIMIT'] = 20480
        self.document(self.a, 1, [1, 3])
        with self.a.get('/tree/export/backup') as r, ZipFile(io.BytesIO(r.data)) as archive:
            doc = json.loads(archive.read('tree.json'))['documents'][0]
            self.assertEqual(set(doc['person_ids']), {1, 3})
            self.assertIn('documents/' + doc['filename'], archive.namelist())
        with tempfile.TemporaryDirectory() as tmp:
            self.app.instance_path = tmp
            runner = self.app.test_cli_runner()
            archive = runner.invoke(args=['backup']).output.strip()
            target = Path(tmp) / 'restored'
            result = runner.invoke(args=['restore-backup', archive, str(target)])
            self.assertEqual(result.exit_code, 0, result.exception)
            self.assertTrue((target / 'instance/documents' / doc['filename']).exists())

    def test_document_and_identity_merge_and_purge(self):
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Алёна', gender='F'))
            db.session.commit()
        self.document(self.a, 1, [1, 5])
        self.a.post('/profile/person', data=dict(tree_context=1, person_id=5))
        self.a.post('/person/merge', data=dict(primary_id=1, pair_id=[1, 5]))
        with self.app.app_context():
            self.assertEqual(Identity.query.one().person_id, 1)
            self.assertEqual([p.id for p in Document.query.one().people], [1])
        self.a.post('/person/1/delete')
        self.a.post('/person/1/purge')
        with self.app.app_context():
            self.assertEqual(Identity.query.count(), 0)
            self.assertFalse(Document.query.one().people)

    def test_document_images_and_csrf(self):
        from PIL import Image
        self.app.config['WTF_CSRF_ENABLED'] = True
        form = self.a.get('/tree/documents/new')
        token = re.search(r'name="csrf_token" value="([^"]+)"', form.text)[1]
        url = '/tree/documents/new'
        self.assertEqual(self.a.post(url).status_code, 400)
        for i, fmt in enumerate(('PNG', 'JPEG'), start=1):
            image = io.BytesIO()
            Image.new('RGB', (12, 12), 'red').save(image, fmt)
            image.seek(0)
            upload = self.a.post(url, data=dict(csrf_token=token, tree_context=1, title='Скан',
                                  category='archive', visibility='private', file=(image, 'doc.' + fmt)))
            self.assertEqual(upload.status_code, 302)
            with self.a.get(f'/tree/documents/{i}/file') as response:
                self.assertEqual(response.mimetype, 'image/' + fmt.lower())

    @patch('hub.local_day', return_value=date(2026, 6, 10))
    def test_upcoming_greeting_draft(self, _day):
        page = self.a.get('/')
        self.assertIn('Сегодня', page.text)
        self.assertIn('66 лет', page.text)
        self.assertIn('Поздравить', page.text)
        self.assertIn('greet=1#comment', page.text)
        self.assertIn('Алёна, с днём рождения!', self.a.get('/person/1?greet=1').text)

    @patch('hub.local_day', return_value=date(2026, 6, 10))
    def test_home_on_this_day_and_photo_scope(self, _day):
        from models import Story
        with self.app.app_context():
            db.session.add_all([
                Story(tree_id=1, title='Старый дом', body='Текст', year=1960, month=6, day=10,
                      people=[db.session.get(Person, 1)]),
                Story(tree_id=1, title='Первый поход', body='Текст', year=1980, month=6, day=10),
                Story(tree_id=1, title='В этом году', body='Текст', year=2026, month=6, day=10),
                Story(tree_id=2, title='Чужой поход', body='Текст', year=1970, month=6, day=10),
                AuditLog(person_id=1, user_id=1, action='update', old_values='Данные журнала')])
            db.session.commit()
        home = self.a.get('/').text
        self.assertIn('В этот день в истории семьи', home)
        self.assertIn('Старый дом', home)
        self.assertIn('Первый поход', home)
        self.assertIn('Обновлённые карточки', home)
        self.assertIn('/tree/gallery/1/preview', home)
        for text in ('Чужой поход', 'В этом году', 'Данные журнала'):
            self.assertNotIn(text, home)
        self.assertNotIn('/tree/gallery/1/preview', self.b.get('/').text)
        self.a.post('/person/1/delete')
        home = self.a.get('/').text
        self.assertIn('Первый поход', home)
        for text in ('Старый дом', 'Обновлённые карточки', '/tree/gallery/1/preview', 'Орлова Алёна'):
            self.assertNotIn(text, home)

    @patch('occasions.local_day', return_value=date(2026, 6, 10))
    def test_scheduled_mail_retry(self, _day):
        self.verified(1, today=True)
        runner = self.app.test_cli_runner()
        cmd = ['occasions', 'send']
        self.assertNotEqual(runner.invoke(args=cmd).exit_code, 0)
        smtp = self.mock_mail()
        smtp.send.side_effect = OSError()
        with self.assertLogs(self.app.logger, level='ERROR'):
            self.assertNotEqual(runner.invoke(args=cmd).exit_code, 0)
        smtp.send.side_effect = None
        self.assertEqual(runner.invoke(args=cmd).exit_code, 0)
        self.assertEqual(smtp.send.call_count, 2)

    def test_inbox_without_mail_and_revocation(self):
        from models import Notice
        self.editor.post('/profile', data=dict(email='3@example.test'))
        self.b.post('/person/2/comments', data=dict(body='@user3, привет!'))
        with self.app.app_context():
            notice = Notice.query.one()
            self.assertEqual(notice.user_id, 3)
            nid = notice.id
        self.assertIn('Вас упомянули', self.editor.get('/notifications?filter=unread').text)
        self.assertNotIn('Вас упомянули', self.a.get('/notifications').text)
        link = '/notifications/read'
        self.assertEqual(self.b.post(link, data=dict(id=nid, action='open')).status_code, 404)
        other = self.client(3)
        response = other.post(link, data=dict(id=nid, action='open'), follow_redirects=True)
        self.assertIn('Переключиться и открыть', response.text)
        self.assertIn('Все уведомления прочитаны', self.editor.get('/notifications?filter=unread').text)
        self.editor.post(link, data=dict(id=nid, action='unread'))
        self.assertIn('Вас упомянули', self.editor.get('/notifications?filter=unread').text)
        self.editor.post(link, data=dict(action='all'))
        self.assertNotIn('Вас упомянули', self.editor.get('/notifications?filter=unread').text)
        uri = self.set_role('viewer')
        self.b.post(uri, data=dict(tree_context=2, action='revoke'))
        self.assertNotIn('Вас упомянули', self.editor.get('/notifications').text)
        with self.app.app_context():
            self.assertEqual(Notice.query.count(), 0)

    def test_inbox_merge_and_join(self):
        self.send()
        self.assertIn('Запрос на слияние', self.b.get('/notifications').text)
        self.b.post('/merge_request/1/reject')
        self.assertIn('Ваш запрос №1 отклонён', self.a.get('/notifications').text)
        _, token = self.invite('viewer')
        self.b.post('/invite/' + token)
        self.assertIn('Новый участник дерева', self.a.get('/notifications').text)
        self.assertNotIn('Новый участник дерева', self.b.get('/notifications').text)

    def test_photo_upload_tag_and_permissions(self):
        from PIL import Image
        from models import PhotoTag
        data = io.BytesIO()
        Image.new('RGB', (1100, 500), 'green').save(data, 'JPEG')
        data.seek(0)
        url = '/tree/gallery'
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=2, surname='Ларин', name='Пётр', gender='M'))
            db.session.commit()
        response = self.editor.post(url + '/upload', data=dict(
            tree_context=2, person_id=2, caption='Прогулка', place='Омск', year=1984, photo=(data, 'pic.jpg')))
        self.assertEqual(response.location, url + '/2')
        detail = response.location
        for pid, status in [(1, 404), (5, 302)]:
            self.assertEqual(self.editor.post(detail, data=dict(tree_context=2, action='tag',
                             person_id=pid, x=30.25, y=12)).status_code, status)
        self.assertEqual(self.editor.post(detail, data=dict(tree_context=2, action='tag',
                         person_id=5, x='nan', y=100)).status_code, 400)
        self.assertIn('Ларин Пётр', self.b.get(detail).text)
        self.assertIn('Прогулка', self.b.get(url + '?person=5&q=омск').text)
        self.assertNotIn('Прогулка', self.a.get(url).text)
        self.assertEqual(self.a.get(detail).status_code, 404)
        self.assertEqual(self.a.get(detail + '/preview').status_code, 404)
        self.set_role('viewer')
        self.assertEqual(self.editor.get(detail).status_code, 200)
        with self.editor.get(detail + '/preview') as preview:
            self.assertTrue(preview.cache_control.no_store)
            with Image.open(io.BytesIO(preview.data)) as img:
                self.assertEqual(img.width, 640)
        self.assertEqual(self.editor.post(detail, data=dict(tree_context=2, action='remove', person_id=5)).status_code, 403)
        self.b.post(detail, data=dict(tree_context=2, action='tag', person_id=5, x=0, y=100))
        with self.app.app_context():
            self.assertEqual(PhotoTag.query.one().x, 0)
        self.b.post(detail, data=dict(tree_context=2, action='remove', person_id=5))
        self.assertNotIn('Прогулка', self.b.get(url + '?person=5').text)

    def test_gallery_missing_and_invalid_files(self):
        self.assertEqual(self.a.get('/tree/gallery/1/preview').status_code, 404)
        self.assertEqual(self.a.get('/tree/gallery/1').status_code, 200)
        invalid = self.a.post('/tree/gallery/upload', data=dict(tree_context=1, person_id=1,
                              photo=(io.BytesIO(b'invalid'), 'fake.jpg')), follow_redirects=True)
        self.assertIn('Выберите снимок', invalid.text)
        self.assertEqual(self.a.post('/tree/gallery/1', data=dict(tree_context=3, action='save')).status_code, 409)
        self.assertEqual(self.a.get('/tree/gallery?person=2').status_code, 404)

    def test_timeline_family_story_and_filters(self):
        data = dict(tree_context=1, title='Переезд на дачу', date='03.1998', body='Первое лето на даче',
                    place='Тула', person_ids=[1, 3])
        url = '/tree/stories/new'
        self.assertEqual(self.a.post(url, data=dict(data, person_ids=[1, 2])).status_code, 404)
        self.assertIn('Укажите год', self.a.post(url, data=dict(data, date='31.02.1998')).text)
        self.assertEqual(self.a.post(url, data=data).status_code, 302)
        page = self.a.get('/tree/timeline?start=1998&end=2001&person=3&q=даче').text
        self.assertIn('03.1998', page)
        self.assertIn('Переезд на дачу', page)
        self.assertIn('Орлова Алёна', page)
        self.assertNotIn('Переезд на дачу', self.a.get('/tree/timeline?kind=birth').text)
        self.assertNotIn('Переезд на дачу', self.b.get('/tree/timeline').text)
        self.assertEqual(self.b.get('/tree/stories/1/edit').status_code, 404)
        self.assertEqual(self.b.post('/tree/stories/1/delete', data=dict(tree_context=2)).status_code, 404)
        self.a.post('/tree/stories/1/edit', data=dict(data, title='Покупка дома', date='1999'))
        self.assertIn('Покупка дома', self.a.get('/tree/timeline').text)
        self.a.post('/tree/stories/1/delete', data=dict(tree_context=1))
        self.assertNotIn('Покупка дома', self.a.get('/tree/timeline').text)

    def test_story_tag_merge_and_backup(self):
        from models import PhotoTag, Story
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Алёна', gender='F'))
            db.session.commit()
        self.a.post('/tree/stories/new', data=dict(tree_context=1, title='Пикник', date='2000',
                                                   body='Встреча семьи', person_ids=[3, 5]))
        self.a.post('/tree/gallery/1', data=dict(action='save', tree_context=1, year=2000, caption='В лесу'))
        self.a.post('/tree/gallery/1', data=dict(action='tag', tree_context=1, person_id=5, x=25, y=50))
        self.a.post('/person/merge', data=dict(primary_id=1, pair_id=[1, 5]))
        with self.app.app_context():
            self.assertEqual(PhotoTag.query.one().person_id, 1)
            self.assertEqual({p.id for p in Story.query.one().people}, {1, 3})
        self.assertIn('В лесу', self.a.get('/tree/timeline?person=1').text)
        with self.a.get('/tree/export/backup') as r, ZipFile(io.BytesIO(r.data)) as z:
            payload = json.loads(z.read('tree.json'))
            self.assertEqual(payload['photo_tags'][0]['x'], 25)
            self.assertEqual(payload['photo_info'][0]['caption'], 'В лесу')
            self.assertEqual(set(payload['stories'][0]['person_ids']), {1, 3})
        self.assertEqual(self.a.post('/person/1/photo/1/delete', data=dict(tree_context=1)).status_code, 302)
        with self.app.app_context():
            self.assertFalse(PhotoTag.query.count())

    def test_statistics_and_book(self):
        from heritage import summary
        with self.app.app_context():
            p = db.session.get(Person, 1)
            p.death_year, p.death_month, p.death_day = 2020, 6, 9
            db.session.get(Person, 3).birth_year = 1957
            db.session.add(Person(id=5, tree_id=1, surname='Ларина', name='Катя', gender='F',
                                  father_id=4, mother_id=1))
            db.session.commit()
            stats = summary({p.id: p for p in Person.query.filter_by(tree_id=1)}, Marriage.query.all())
            self.assertEqual(stats['depth'][5], 3)
            self.assertEqual(stats['average'], 59)
            self.assertEqual(stats['known'], 1)
        self.assertIn('59,0', self.a.get('/tree/statistics').text)
        self.a.post('/tree/stories/new', data=dict(tree_context=1, title='<Семья & друзья>',
                    date='2001', body='Заметки\n' * 1100, person_ids=3))
        with self.a.get('/tree/export/book') as book:
            self.assertTrue(book.data.startswith(b'%PDF-'))
            self.assertTrue(book.cache_control.no_store)
            self.assertIn('family-book-1', book.headers['Content-Disposition'])
        self.set_role('viewer')
        for path in ('/tree/timeline', '/tree/gallery', '/tree/statistics'):
            self.assertEqual(self.editor.get(path).status_code, 200)
        for path in ('/tree/stories/new', '/tree/export/book'):
            self.assertEqual(self.editor.get(path).status_code, 403)
        self.assertEqual(self.editor.post('/tree/stories/new', data=dict(tree_context=2)).status_code, 403)

    def test_linked_person_notices_no_extra_mail(self):
        from models import Notice
        smtp = self.mock_mail()
        self.editor.post('/profile/person', data=dict(person_id=2, tree_context=2))
        with self.app.app_context():
            db.session.add(Photo(person_id=2, filename='family.jpg'))
            db.session.commit()
        for x in [17, 18]:
            self.b.post('/tree/gallery/2', data=dict(tree_context=2, action='tag', person_id=2, x=x, y=40))
        data = dict(tree_context=2, title='Семейный праздник', date='1980', body='Встреча', person_ids=2)
        self.b.post('/tree/stories/new', data=data)
        self.b.post('/tree/stories/1/edit', data=data)
        with self.app.app_context():
            self.assertEqual(Notice.query.count(), 2)
            photo = Notice.query.filter_by(kind='photo').one().id
            story = Notice.query.filter_by(kind='story').one().id
        c = self.client(3, 3)
        self.assertIn('Переключиться и открыть', c.get('/notifications').text)
        self.assertEqual(c.post('/notifications/read', data=dict(action='open', id=photo)).location, '/tree/gallery/2')
        self.assertEqual(c.post('/notifications/read', data=dict(action='open', id=story)).location, '/tree/timeline#story-1')
        self.b.post('/tree/gallery/2', data=dict(tree_context=2, action='remove', person_id=2))
        self.b.post('/tree/stories/1/delete', data=dict(tree_context=2))
        with self.app.app_context():
            self.assertEqual(Notice.query.count(), 0)
        smtp.send.assert_not_called()

    def test_positions_per_account_and_tree(self):
        from models import GraphPosition
        self.set_role('viewer')
        url = '/tree/positions'
        pos = dict(id=2, x=-156.5, y=0)
        self.assertEqual(self.editor.post(url, json=dict(tree=2, positions=[pos])).status_code, 200)
        self.assertIn('-156.5', self.client(3, 2).get('/tree?view=tree').text)
        self.assertNotIn('-156.5', self.b.get('/tree?view=tree').text)
        self.assertEqual(self.editor.post(url, json=dict(tree=3, reset=True)).status_code, 409)
        for changes, status in [([dict(pos, id=1)], 404), ([dict(pos, x=float('nan'))], 400),
                                ([dict(pos, x=None)], 400), ([dict(pos, y=True)], 400),
                                ([dict(pos, y=200), dict(pos, id=3)], 404)]:
            self.assertEqual(self.editor.post(url, json=dict(tree=2, positions=changes)).status_code, status)
        self.b.post(url, json=dict(tree=2, reset=True))
        with self.app.app_context():
            self.assertEqual(GraphPosition.query.one().y, 0)
        self.editor.post(url, json=dict(tree=2, reset=True))
        with self.app.app_context():
            self.assertFalse(GraphPosition.query.count())

    def test_positions_csrf(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        form = self.a.get('/tree?view=tree')
        token = re.search(r'name="csrf-token" content="([^"]+)"', form.text)[1]
        data = dict(tree=1, positions=[dict(id=1, x=1, y=2)])
        self.assertEqual(self.a.post('/tree/positions', json=data).status_code, 400)
        self.assertEqual(self.a.post('/tree/positions', json=data, headers={'X-CSRFToken':token}).status_code, 200)

    def test_quality_dates_and_cycles(self):
        from quality import problems, completeness
        with self.app.app_context():
            people = {p.id: p for p in Person.query.filter_by(tree_id=1)}
            mother = people[1]
            child = people[4]
            child.birth_year = 1960
            self.assertFalse(problems(people, [], date(2026, 1, 1)))
            score = completeness(people)[1]
            self.assertNotIn('фотография', score['missing'])
            self.assertIn('место рождения', score['missing'])
            child.birth_year = 1950
            child.death_year = 1945
            mother.father_id = 4
            db.session.commit()
        check = self.a.get('/tree/check').text
        for message in ['Смерть раньше рождения', 'Замкнутая цепочка', 'Родитель не старше ребёнка']:
            self.assertIn(message, check)
        self.assertNotIn('Сомова', check)
        self.assertIn('Карточка заполнена', self.a.get('/person/1').text)
        self.assertNotIn('Орлова Алёна', self.b.get('/tree/check').text)

    def test_map_chronicle_and_checks(self):
        data = dict(tree_context=1, person_id=1, date='05.1948', origin='Тула', destination='Самара',
                    note='Запись в дневнике')
        self.assertEqual(self.a.post('/tree/moves/new', data=dict(data, person_id=2)).status_code, 404)
        self.assertIn('Укажите год', self.a.post('/tree/moves/new', data=dict(data, date='вчера')).text)
        self.assertEqual(self.a.post('/tree/moves/new', data=data).status_code, 302)
        page = self.a.get('/tree/map').text
        self.assertIn('Тула → Самара', page)
        self.assertNotIn('api-maps.yandex', page)
        self.assertNotIn('Самара', self.a.get('/tree/map?start=1960').text)
        self.assertNotIn('Самара', self.a.get('/tree/map?person=3').text)
        self.assertIn('Переезд раньше рождения', self.a.get('/tree/check').text)
        self.assertIn('Запись в дневнике', self.a.get('/tree/timeline?kind=move').text)
        self.assertNotIn('Самара', self.b.get('/tree/map').text)
        self.assertEqual(self.b.get('/tree/moves/1/edit').status_code, 404)
        self.assertEqual(self.b.post('/tree/moves/1/delete', data=dict(tree_context=2)).status_code, 404)
        self.a.post('/tree/moves/1/edit', data=dict(data, date='1980'))
        self.assertNotIn('Переезд раньше рождения', self.a.get('/tree/check').text)
        self.a.post('/tree/moves/1/delete', data=dict(tree_context=1))
        self.assertNotIn('Самара', self.a.get('/tree/map').text)

    @patch('journeys.geocode', return_value=(0.0, 0.0))
    def test_map_optional_provider(self, geocode):
        self.app.config['YANDEX_MAPS_API_KEY'] = 'test'
        with self.app.app_context():
            db.session.get(Person, 1).birth_city = 'Москва'
            db.session.get(Person, 4).birth_city = 'Тверь'
            db.session.commit()
        self.assertNotIn('"actual": false', self.a.get('/tree/map').text)
        geocode.assert_not_called()
        page = self.a.get('/tree/map?compare=1&geo=1').text
        self.assertIn('"actual": false', page)
        self.assertIn('"coords": [0.0, 0.0]', page)
        self.assertEqual(geocode.call_count, 2)
        self.set_role('viewer')
        self.assertEqual(self.editor.get('/tree/moves/new').status_code, 403)
        self.assertEqual(self.editor.get('/tree/check').status_code, 200)

    def recording(self):
        import wave
        data = io.BytesIO()
        with wave.open(data, 'wb') as sound:
            sound.setparams((1, 2, 8000, 0, 'NONE', ''))
            sound.writeframes(b'\x00\x00' * 800)
        data.seek(0)
        return data, 'sample.wav'

    def test_audio_access_range_and_delete(self):
        url = '/tree/audio'
        data = dict(tree_context=2, title='Старый двор', person=2)
        self.assertEqual(self.b.post(url, data=dict(data, person=1, recording=self.recording())).status_code, 404)
        self.assertEqual(self.b.post(url, data=dict(data, recording=self.recording())).status_code, 302)
        self.assertIn('Старый двор', self.editor.get(url).text)
        self.assertNotIn('Старый двор', self.a.get(url).text)
        link = url + '/1/file'
        self.assertEqual(self.a.get(link).status_code, 404)
        self.set_role('viewer')
        with self.editor.get(link, headers={'Range':'bytes=0-3'}) as result:
            self.assertEqual(result.status_code, 206)
            self.assertEqual(result.data, b'RIFF')
            self.assertTrue(result.cache_control.no_store)
        self.assertEqual(self.editor.post(url + '/1/delete', data=dict(tree_context=2)).status_code, 403)
        self.assertEqual(self.editor.post(url, data=dict(data, recording=self.recording())).status_code, 403)
        self.b.post('/person/2/delete')
        self.assertEqual(self.editor.get(link).status_code, 404)
        self.b.post('/person/2/restore')
        self.b.post(url + '/1/delete', data=dict(tree_context=2))
        self.assertEqual(list(Path(self.app.config['AUDIO_FOLDER']).iterdir()), [])

    def test_audio_invalid_and_limit(self):
        url = '/tree/audio'
        data = dict(tree_context=1, title='Дом', person=1)
        self.assertIn('Не удалось прочитать', self.a.post(url, data=dict(data, recording=(io.BytesIO(b'html'), 'x.mp3'))).text)
        self.app.config['AUDIO_LIMIT'] = 512
        self.assertEqual(self.a.post(url, data=dict(data, recording=self.recording())).status_code, 413)
        self.assertEqual(list(Path(self.app.config['AUDIO_FOLDER']).iterdir()), [])

    def test_memories_relocations_and_positions_merge_backup_purge(self):
        from models import Memory, Relocation, GraphPosition
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Алёна', gender='F'))
            db.session.commit()
        self.a.post('/tree/positions', json=dict(tree=1, positions=[dict(id=5, x=12, y=20)]))
        self.a.post('/tree/moves/new', data=dict(tree_context=1, person_id=5, date='1999',
                                                origin='Тверь', destination='Псков'))
        self.a.post('/tree/audio', data=dict(tree_context=1, person=5, title='Поездка', recording=self.recording()))
        self.a.post('/person/merge', data=dict(primary_id=1, pair_id=[1, 5]))
        with self.app.app_context():
            for model in (Memory, Relocation, GraphPosition):
                self.assertEqual(model.query.one().person_id, 1)
        with self.a.get('/tree/export/backup') as r, ZipFile(io.BytesIO(r.data)) as z:
            payload = json.loads(z.read('tree.json'))
            self.assertEqual(payload['relocations'][0]['destination'], 'Псков')
            name = payload['memories'][0]['filename']
            self.assertEqual(z.read('audio/' + name)[:4], b'RIFF')
        with tempfile.TemporaryDirectory() as tmp:
            self.app.instance_path = tmp
            runner = self.app.test_cli_runner()
            archive = runner.invoke(args=['backup']).output.strip()
            target = Path(tmp) / 'restored'
            self.assertEqual(runner.invoke(args=['restore-backup', archive, str(target)]).exit_code, 0)
            self.assertTrue((target / 'instance/audio' / name).exists())
        self.a.post('/person/1/delete')
        self.a.post('/person/1/purge')
        self.assertFalse((Path(self.app.config['AUDIO_FOLDER']) / name).exists())

    def test_login_on_lan_after_cookie_loss(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        url = 'http://192.168.0.156:5000'
        with self.app.app_context():
            db.session.get(User, 1).password_hash = generate_password_hash('local-test')
            db.session.commit()
        client = self.app.test_client()
        page = client.get('/login', base_url=url)
        self.assertTrue(page.cache_control.no_store)
        self.assertIn('mytreefamily_session=', page.headers['Set-Cookie'])
        data = dict(username='user1', password='local-test',
                    csrf_token=re.search('name="csrf_token" value="([^"]+)"', page.text)[1])
        without_cookie = self.app.test_client(use_cookies=False)
        failed = without_cookie.post('/login', base_url=url, data=data)
        self.assertEqual(failed.status_code, 400)
        self.assertIn('Разрешите cookie', failed.text)
        self.assertNotIn(data['password'], failed.text)
        fresh = self.app.test_client()
        token = fresh.get('/login/session', base_url=url)
        self.assertTrue(token.cache_control.no_store)
        self.assertEqual(fresh.post('/login', base_url=url, data=data).status_code, 400)
        data['csrf_token'] = token.json['csrf_token']
        self.assertEqual(fresh.post('/login', base_url=url, data=data).status_code, 302)
        self.assertIn('Дерево 1', fresh.get('/tree', base_url=url).text)

    def test_csrf_survives_restart(self):
        from config import local_secret
        with tempfile.TemporaryDirectory() as root:
            key = local_secret(root)
            self.assertEqual((Path(root) / 'secret_key').stat().st_mode & 0o077, 0)
            self.app.config.update(SECRET_KEY=key, WTF_CSRF_ENABLED=True)
            client = self.app.test_client()
            token = client.get('/login/session').json['csrf_token']
            other = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                                    SECRET_KEY=local_secret(root), MAIL_SUPPRESS_SEND=True))
            with other.app_context():
                self.addCleanup(db.engine.dispose)
            second = other.test_client()
            name = self.app.config['SESSION_COOKIE_NAME']
            second.set_cookie(name, client.get_cookie(name).value)
            data = dict(username='user1', password='unused', csrf_token=token)
            self.assertIn('Неверное имя', second.post('/login', data=data).text)
            self.assertEqual(second.post('/login', data=dict(data, csrf_token='broken')).status_code, 400)

    def test_home_and_news_permissions(self):
        data = dict(tree_context=2, title='Собираемся летом', body='<script>пример</script>')
        self.assertEqual(self.editor.post('/tree/news', data=data).status_code, 302)
        self.assertIn(data['title'], self.b.get('/').text)
        self.assertNotIn(data['title'], self.a.get('/').text)
        self.assertNotIn(data['body'], self.b.get('/tree/news').text)
        self.assertEqual(self.a.post('/tree/news', data=dict(data, id=1)).status_code, 409)
        self.assertEqual(self.a.post('/tree/news', data=dict(data, id=1, tree_context=1)).status_code, 404)
        self.set_role('viewer')
        self.assertIn(data['title'], self.editor.get('/tree/news').text)
        self.assertEqual(self.editor.post('/tree/news', data=data).status_code, 403)
        self.b.post('/tree/news', data=dict(data, id=1, title='Встреча в июле'))
        self.assertIn('Встреча в июле', self.b.get('/').text)
        self.b.post('/tree/news', data=dict(tree_context=2, action='delete', id=1))
        self.assertNotIn('Встреча в июле', self.b.get('/').text)

    def test_branch_comparison(self):
        url = '/tree/compare?left=1&right=3'
        self.assertIn('В обеих ветвях · 1', self.a.get(url).text)
        self.assertIn('В обеих ветвях · 0', self.a.get(url + '&mode=ancestors').text)
        self.assertEqual(self.b.get(url).status_code, 404)
        self.assertEqual(self.a.get('/tree/compare?left=1&right=2').status_code, 404)
        with self.app.app_context():
            db.session.get(Person, 4).deleted_at = utc_now()
            db.session.commit()
        self.assertIn('В обеих ветвях · 0', self.a.get(url).text)
        self.assertNotIn('Орлов Ян', self.a.get('/').text)

    def test_album_and_year(self):
        with self.app.app_context():
            db.session.add(Photo(person_id=2, filename='other.jpg'))
            db.session.commit()
        path = '/tree/gallery/albums/'
        data = dict(tree_context=1, title='Юбилей', photos=1)
        self.a.post('/tree/gallery/1', data=dict(action='save', tree_context=1, year=2000, caption='За столом'))
        self.assertEqual(self.a.post(path + 'new', data=dict(data, photos=2)).status_code, 404)
        result = self.a.post(path + 'new', data=data, follow_redirects=True)
        self.assertIn('Юбилей', result.text)
        self.assertIn('За столом', result.text)
        self.assertIn('checked', self.a.get(path + '1').text)
        self.assertNotIn('За столом', self.a.get('/tree/gallery?album=1&year=1999').text)
        self.assertIn('За столом', self.a.get('/tree/gallery?album=1&year=2000').text)
        self.assertEqual(self.b.get('/tree/gallery?album=1').status_code, 404)
        self.assertEqual(self.b.get(path + '1').status_code, 404)
        self.set_role('viewer')
        self.assertEqual(self.editor.get(path + 'new').status_code, 403)
        self.a.post(path + '1', data=dict(tree_context=1, action='delete'))
        self.assertEqual(self.a.get(path + '1').status_code, 404)
        self.assertIn('За столом', self.a.get('/tree/gallery').text)

    def test_document_transcript_privacy_and_draft(self):
        self.document(self.b, 2, [2], 'private')
        path = '/tree/documents/1/text'
        data = dict(tree_context=2, action='recognize', page=1, content='Моя запись')
        self.assertEqual(self.editor.get(path).status_code, 404)
        self.assertEqual(self.editor.post(path, data=data).status_code, 404)
        with patch('documents.recognize', return_value='Уездное училище') as recognize:
            draft = self.b.post(path, data=data).text
            self.assertIn('Моя запись', draft)
            self.assertIn('Уездное училище', draft)
            recognize.assert_called_once()
        self.assertNotIn('Уездное училище', self.b.get(path).text)
        self.b.post(path, data=dict(data, action='save', content='Уездное училище'))
        self.assertIn('Уездное училище', self.b.get(path).text)
        query = '/tree/documents?q=УЧИЛИЩЕ'
        self.assertIn('Семейная грамота', self.b.get(query).text)
        self.assertNotIn('Семейная грамота', self.editor.get(query).text)
        self.b.post('/tree/documents/1/edit', data=dict(tree_context=2, title='Диплом',
                    visibility='tree', category='education', person_ids=2))
        self.set_role('viewer')
        self.assertIn('Уездное училище', self.editor.get(path).text)
        self.assertEqual(self.editor.post(path, data=data).status_code, 403)
        self.b.post('/tree/documents/1/delete', data=dict(tree_context=2))
        self.assertEqual(self.b.get(path).status_code, 404)

    def test_undo_edit(self):
        path = '/person/2/history'
        self.edit_fields(self.editor,2,dict(surname='Сомова', name='Алёна', birth_city='Ярославль'))
        data = dict(tree_context=2)
        undo = path + '/1/undo'
        page = self.b.get(path)
        self.assertIn(undo, page.text)
        self.assertIn('Омск', page.text)
        self.assertEqual(self.a.post(undo, data=dict(tree_context=1)).status_code, 404)
        self.set_role('viewer')
        self.assertEqual(self.editor.post(undo, data=data).status_code, 403)
        self.assertNotIn('Омск', self.editor.get(path).text)
        self.assertEqual(self.b.post(undo, data={}).status_code, 409)
        self.assertEqual(self.b.post(undo, data=data).status_code, 302)
        self.assertEqual(self.b.post(undo, data=data).status_code, 409)
        with self.app.app_context():
            p = db.session.get(Person, 2)
            self.assertEqual((p.birth_city, p.birth_year, p.social_vk), ('Омск', 1960, 'Приватный профиль'))
            self.assertEqual(AuditLog.query.filter_by(action='undo').count(), 1)
            p.birth_city = 'Новосибирск'
            db.session.commit()
        self.assertEqual(self.b.post(path + '/2/undo', data=data).status_code, 409)
        self.assertNotIn('Повторить правку', self.b.get(path).text)

    def test_automatic_backup_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.app.instance_path = tmp
            runner = self.app.test_cli_runner()
            manual = Path(runner.invoke(args=['backup']).output.strip())
            self.assertNotEqual(runner.invoke(args=['backup', '--keep', '1']).exit_code, 0)
            for _ in range(3):
                result = runner.invoke(args=['backup', '--automatic', '--keep', '2'])
                self.assertEqual(result.exit_code, 0, result.exception)
            self.assertTrue(manual.is_file())
            auto = manual.parent / 'automatic'
            self.assertEqual(len(list(auto.glob('*.zip'))), 2)
            with ZipFile(result.output.strip()) as z:
                self.assertIsNone(z.testzip())

    def test_archive_includes_news_albums_and_text(self):
        self.document(self.a, 1, [1])
        self.a.post('/tree/documents/1/text', data=dict(tree_context=1, action='save', content='Школа'))
        self.a.post('/tree/gallery/albums/new', data=dict(tree_context=1, title='Праздник', photos=1))
        self.a.post('/tree/news', data=dict(tree_context=1, title='Встреча', body='Завтра'))
        with self.a.get('/tree/export/backup') as r, ZipFile(io.BytesIO(r.data)) as z:
            data = json.loads(z.read('tree.json'))
            self.assertEqual(data['documents'][0]['text'], 'Школа')
            self.assertEqual(data['albums'][0]['photo_ids'], [1])
            self.assertEqual(data['news'][0]['title'], 'Встреча')

    def graph_data(self, suffix='', client=None):
        response = (client or self.a).get('/tree?view=tree' + suffix)
        self.assertEqual(response.status_code, 200)
        data = re.search(r'nodes: (\[.*?\]), edges: (\[.*?\]),\n +positions: (\{.*?\}), tree:', response.text)
        self.assertIsNotNone(data)
        return tuple(json.loads(group) for group in data.groups())

    @patch('family_graph.local_day', return_value=date(2026, 6, 9))
    def test_graph_portraits_ages_and_relationships(self, _day):
        from PIL import Image
        with self.app.app_context():
            person = db.session.get(Person, 1)
            person.photo = 'portrait.jpg'
            db.session.add(Photo(person_id=1, filename=person.photo))
            db.session.commit()
        Image.new('RGB', (400, 200)).save(Path(self.app.config['UPLOAD_FOLDER']) / 'portrait.jpg')
        nodes, _, _ = self.graph_data('&branch=ancestors&focus=4')
        people = {node['id']: node for node in nodes}
        self.assertEqual(people[1]['age'], 65)
        self.assertEqual(people[1]['relation'], 'мать')
        self.assertEqual(people[3]['relation'], 'отец')
        self.assertIsNone(people[3]['age'])
        self.assertIsNone(people[3]['portrait'])
        url = people[1]['portrait']
        self.assertNotIn('portrait.jpg', url)
        with self.a.get(url) as result:
            self.assertTrue(result.cache_control.no_store)
            with Image.open(io.BytesIO(result.data)) as image:
                self.assertEqual(image.size, (128, 64))
        self.assertEqual(self.b.get(url).status_code, 404)
        with self.app.app_context():
            person = db.session.get(Person, 1)
            person.death_year, person.death_month, person.death_day = 2000, 6, 10
            db.session.commit()
        self.assertEqual(self.graph_data('&branch=descendants&focus=1')[0][0]['age'], 40)
        self.a.post('/person/1/delete')
        self.assertEqual(self.a.get(url).status_code, 404)
        self.assertFalse(any(node['portrait'] for node in self.graph_data()[0]))

    def test_graph_branch_levels_and_isolated_positions(self):
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Инна', gender='F', father_id=4))
            db.session.commit()
        self.a.post('/tree/positions', json=dict(tree=1, positions=[dict(id=4, x=37, y=8)]))
        nodes, edges, positions = self.graph_data('&branch=ancestors&focus=5')
        self.assertEqual({p['id']: p['generation'] for p in nodes}, {5: 0, 4: 1, 3: 2, 1: 2})
        self.assertEqual(positions, {})
        self.assertEqual(len([e for e in edges if e['kind'] == 'parents']), 3)
        nodes, edges, _ = self.graph_data('&branch=descendants&focus=1&depth=1')
        self.assertEqual([p['id'] for p in nodes], [1, 4])
        self.assertEqual([(e['from'], e['to']) for e in edges], [(1, 4)])
        nodes, _, _ = self.graph_data('&branch=descendants&focus=1&depth=0')
        self.assertEqual([p['id'] for p in nodes], [1, 4, 5])
        self.assertEqual(self.graph_data()[2], {'4': {'x': 37, 'y': 8}})

    def test_graph_kinship_chain(self):
        with self.app.app_context():
            db.session.add_all([Person(id=5, tree_id=1, surname='Орлова', name='Инна', gender='F', father_id=4),
                                Person(id=6, tree_id=1, surname='Орлов', name='Иван', gender='M')])
            db.session.commit()
        page = self.a.get('/tree/kinship?first=5&second=1').text
        self.assertIn('branch=path', page)
        nodes, edges, _ = self.graph_data('&branch=path&focus=5&target=1')
        self.assertEqual([p['id'] for p in nodes], [5, 4, 1])
        self.assertEqual([(e['from'], e['to'], e['label']) for e in edges], [(5, 4, 'отец'), (4, 1, 'мать')])
        self.assertEqual(self.graph_data('&branch=path&focus=1&target=3')[1][0]['label'], 'муж')
        self.assertIn('Связь не найдена', self.a.get('/tree?view=tree&branch=path&focus=1&target=6').text)

    def test_graph_access_and_identity(self):
        self.set_role('viewer')
        with self.app.app_context():
            db.session.add(Identity(user_id=3, tree_id=2, person_id=2))
            db.session.get(Person, 4).deleted_at = utc_now()
            db.session.commit()
        chart = '/tree?view=tree'
        viewer = self.editor.get(chart).text
        self.assertIn('Где я?', viewer)
        self.assertIn('Кем мне приходится?', viewer)
        self.assertNotIn('download-graph', viewer)
        self.assertNotIn('graph_export.js', viewer)
        self.assertNotIn('Где я?', self.b.get(chart).text)
        self.assertIn('download-graph', self.b.get(chart).text)
        self.assertIn('На графе', self.a.get('/person/1').text)
        for args in ('&focus=2', '&branch=ancestors&focus=4', '&branch=path&focus=1&target=2',
                     '&branch=descendants&focus=2', '&branch=ancestors&focus=1&search=Лев'):
            self.assertEqual(self.a.get(chart + args).status_code, 404)
        for args in ('&branch=missing', '&branch=descendants&focus=1&depth=-1', '&depth=abc'):
            self.assertEqual(self.a.get(chart + args).status_code, 400)

    def test_graph_sibling_edges_and_cycles(self):
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Инна', gender='F',
                                  father_id=3, mother_id=1))
            db.session.flush()
            db.session.add(SiblingLink(tree_id=1, person1_id=4, person2_id=5, relation_type='sibling'))
            db.session.get(Person, 1).father_id = 4
            db.session.commit()
        nodes, edges, _ = self.graph_data('&branch=descendants&focus=1')
        self.assertEqual({p['id']: p['generation'] for p in nodes}, {1: 0, 4: 1, 5: 1})
        self.assertEqual(len([edge for edge in edges if edge['kind'] == 'siblings']), 1)

    def test_library_article_rights_and_archive(self):
        path = '/tree/encyclopedia'
        data = dict(tree_context=2, title='Пирог с черёмухой', category='recipes',
                    body='Выпекать 45 минут <тест>', source='Записная книжка', person_ids=2)
        self.assertEqual(self.editor.post(path + '/new', data=dict(data, tree_context=3)).status_code, 409)
        self.assertEqual(self.editor.post(path + '/new', data=dict(data, person_ids=1)).status_code, 404)
        response = self.editor.post(path + '/new', data=data, follow_redirects=True)
        self.assertIn('Выпекать 45 минут &lt;тест&gt;', response.text)
        self.assertIn('/person/2', response.text)
        self.assertIn(data['title'], self.b.get('/person/2').text)
        self.assertIn(data['title'], self.b.get(path + '?topic=recipes&q=ЧЕРЕМУХОЙ').text)
        self.assertNotIn(data['title'], self.b.get(path + '?topic=places').text)
        self.assertEqual(self.a.get(path + '/1').status_code, 404)
        self.assertEqual(self.a.post(path + '/1/delete', data=dict(tree_context=1)).status_code, 404)
        self.set_role('viewer')
        self.assertIn(data['source'], self.editor.get(path + '/1').text)
        for sub in ('/new', '/1/edit', '/1/delete'):
            self.assertEqual(self.editor.post(path + sub, data=data).status_code, 403)
        self.assertEqual(self.b.post(path + '/1/edit', data=dict(data, title='Бабушкин рецепт')).status_code, 302)
        with self.b.get('/tree/export/backup') as r, ZipFile(io.BytesIO(r.data)) as z:
            payload = json.loads(z.read('tree.json'))
            self.assertEqual(payload['articles'][0]['title'], 'Бабушкин рецепт')
            self.assertEqual(payload['articles'][0]['person_ids'], [2])
            self.assertNotIn('favorites', payload)
            self.assertNotIn('activity', payload)
        self.b.post(path + '/1/delete', data=data)
        self.assertEqual(self.b.get(path + '/1').status_code, 404)
        self.assertEqual(self.b.get('/person/2').status_code, 200)

    def test_library_private_favorites_and_revocation(self):
        from models import Favorite
        path = '/tree/favorites'
        uri = self.set_role('viewer')
        data = dict(tree_context=2, action='add')
        self.assertEqual(self.editor.post(path + '/1', data=data).status_code, 404)
        self.assertEqual(self.editor.post(path + '/2', data=dict(data, tree_context=3)).status_code, 409)
        for _ in range(2):
            self.assertEqual(self.editor.post(path + '/2', data=data).status_code, 302)
        self.assertIn('Сомова Алена', self.editor.get(path).text)
        self.assertIn('★ Избранные', self.editor.get('/').text)
        self.assertNotIn('Сомова Алена', self.b.get(path).text)
        self.assertNotIn('★ Избранные', self.client(3).get('/').text)
        self.b.post('/person/2/delete')
        self.assertNotIn('Сомова Алена', self.editor.get(path).text)
        self.b.post('/person/2/restore')
        self.assertIn('Сомова Алена', self.editor.get(path).text)
        self.editor.post(path + '/2', data=dict(data, action='remove'))
        self.assertNotIn('Сомова Алена', self.editor.get(path).text)
        self.editor.post(path + '/2', data=data)
        self.b.post(uri, data=dict(tree_context=2, action='revoke'))
        with self.app.app_context():
            self.assertEqual(Favorite.query.count(), 0)

    def test_library_merge_purge(self):
        from models import Article, Favorite
        with self.app.app_context():
            db.session.add(Person(id=5, tree_id=1, surname='Орлова', name='Алёна', gender='F'))
            db.session.commit()
        self.a.post('/tree/encyclopedia/new', data=dict(tree_context=1, title='Дом', body='На реке',
                                                     category='places', person_ids=[5, 1]))
        self.a.post('/tree/favorites/5', data=dict(tree_context=1, action='add'))
        self.a.post('/person/merge', data=dict(primary_id=1, pair_id=[1, 5]), follow_redirects=True)
        with self.app.app_context():
            self.assertEqual(Favorite.query.one().person_id, 1)
            self.assertEqual([p.id for p in Article.query.one().people], [1])
        self.a.post('/person/1/delete')
        self.assertNotIn('Орлова Алёна', self.a.get('/tree/encyclopedia/1').text)
        self.a.post('/person/1/purge')
        with self.app.app_context():
            self.assertEqual(Favorite.query.count(), 0)
            self.assertFalse(Article.query.one().people)
        self.assertIn('удалена окончательно', self.a.get('/tree/activity').text)

    def test_search_cross_tree_and_private_text(self):
        self.document(self.b, 2, [2], 'private')
        self.b.post('/tree/documents/1/text', data=dict(tree_context=2, action='save', content='Секретный диплом'))
        self.assertIn('Семейная грамота', self.b.get('/search?q=диплом').text)
        self.assertNotIn('Семейная грамота', self.editor.get('/search?q=диплом').text)
        c = self.client(3)
        self.assertNotIn('Секретный диплом', c.get('/search?scope=all&q=диплом').text)
        self.assertNotIn('Сомова Алена', c.get('/search?q=Омск').text)
        self.assertIn('Сомова Алена', c.get('/search?scope=all&q=омск+алёна').text)
        self.assertNotIn('Орлова Алёна', c.get('/search?scope=all&q=Орлова').text)
        data = dict(tree_context=3, target_tree=2, kind='people', key=2)
        self.assertEqual(c.post('/search/open', data=dict(data, target_tree=1)).status_code, 403)
        self.assertEqual(c.post('/search/open', data=dict(data, kind='invalid')).status_code, 400)
        self.assertEqual(c.post('/search/open', data=data).location, '/person/2')
        self.assertIn('Сомова Алена', c.get('/person/2').text)
        self.assertEqual(c.post('/search/open', data=data).status_code, 409)
        uri = self.set_role('viewer')
        self.b.post(uri, data=dict(tree_context=2, action='revoke'))
        self.assertNotIn('Сомова Алена', c.get('/search?scope=all&q=Омск').text)
        self.assertEqual(c.post('/search/open', data=data).status_code, 403)

    def test_search_sections_and_deep_links(self):
        from models import Album, Article, Memory, NewsPost, PhotoInfo, Relocation, Story, Comment
        with self.app.app_context():
            db.session.add_all([
                Article(tree_id=1, editor_id=1, category='places', title='Крымская улица', body='Дом'),
                PhotoInfo(photo_id=1, caption='Берег', place='Крым'),
                Album(tree_id=1, title='Крым летом'),
                Memory(title='Песня', description='Крым', person_id=1, filename='song.ogg'),
                Relocation(person_id=1, origin='Крым', destination='Москва', year=1950),
                Story(tree_id=1, year=1980, title='Отпуск', body='Крым', people=[db.session.get(Person, 1)]),
                Comment(person_id=1, user_id=1, body='Крым <script>пример</script>'),
                NewsPost(tree_id=1, author_id=1, title='Гости', body='Крым')])
            db.session.flush()
            db.session.add_all(NewsPost(tree_id=1, author_id=1, title='Событие', body='Тест') for _ in range(21))
            db.session.commit()
        url = '/search?q=КРЫМ'
        page = self.a.get(url).text
        self.assertIn('Найдено · 8', page)
        self.assertNotIn('<script>пример', page)
        for href in ['/tree/encyclopedia/1', '/tree/gallery/1', '/tree/gallery?album=1',
                     '/tree/audio#audio-1', '/tree/timeline#story-1', '/person/1#comment-1',
                     '/tree/news?post=1#post-1']:
            self.assertIn(href, page)
            response = self.a.get(href)
            self.assertEqual(response.status_code, 200)
            if '#' in href:
                self.assertIn('id="' + href.split('#')[1] + '"', response.text)
        self.assertIn('Найдено · 1', self.a.get(url + '&section=audio').text)
        self.assertIn('Далее →', self.a.get('/search?q=Событие').text)
        self.assertIn('Назад', self.a.get('/search?q=Событие&page=2').text)
        self.a.post('/person/1/delete')
        self.assertIn('Найдено · 3', self.a.get(url).text)

    def test_search_pagination_ranges_and_stale_page(self):
        with self.app.app_context():
            # Only synthetic records. The same query must obey the
            # existing section/scope visibility on every page.
            db.session.add_all(Person(tree_id=3, surname='Найденные', name=f'Персона{i:02}', gender='M')
                               for i in range(25))
            db.session.add_all(Person(tree_id=2, surname='Найденные', name=f'Другая{i:02}', gender='F')
                               for i in range(17))
            db.session.add(Person(tree_id=1, surname='Найденные', name='Не видимый', gender='F'))
            db.session.commit()
        c = self.client(3)
        query = '/search?q=Найденные&section=people&scope=all'
        last = c.get(query + '&page=999', follow_redirects=True)
        self.assertEqual(len(last.history), 1)
        self.assertEqual(last.history[0].status_code, 302)
        self.assertEqual(last.request.args.get('page'), '3')
        self.assertEqual(last.request.args.get('q'), 'Найденные')
        self.assertEqual(last.request.args.get('section'), 'people')
        self.assertEqual(last.request.args.get('scope'), 'all')
        self.assertIn('Показано 41–42 из 42', last.text)
        self.assertIn('Страница 3 из 3', last.text)
        self.assertNotIn('Попробуйте сократить запрос', last.text)
        self.assertNotIn('Далее →', last.text)
        first = c.get(query)
        self.assertIn('Найдено · 42', first.text)
        self.assertIn('Показано 1–20 из 42', first.text)
        self.assertIn('Страница 1 из 3', first.text)
        self.assertNotIn('Не видимый', first.text)
        second = c.get(query + '&page=2')
        self.assertIn('Показано 21–40 из 42', second.text)
        self.assertIn('Страница 2 из 3', second.text)
        self.assertIn('← Назад', second.text)
        self.assertIn('Далее →', second.text)
        empty = c.get('/search?q=Несуществующий&section=people&scope=all&page=999')
        self.assertEqual(empty.status_code, 200)
        self.assertIn('Найдено · 0', empty.text)
        self.assertNotIn('Страница 999', empty.text)
        self.assertNotIn('← Назад', empty.text)

    def test_activity_owner_filters_and_private_logins(self):
        from models import Activity
        _, token = self.invite('viewer')
        self.b.post('/invite/' + token)
        self.a.post('/person/1/comments', data=dict(body='Скрытый текст комментария'))
        self.edit_fields(self.a,1,dict(surname='Орлова', name='Алёна', birth_city='Суздаль'))
        self.assertEqual(self.b.get('/tree/activity').status_code, 403)
        self.assertEqual(self.editor.get('/tree/activity').status_code, 403)
        page = self.a.get('/tree/activity').text
        for label in ('Создано приглашение', 'Принято приглашение', 'Добавлен комментарий', 'Изменена карточка'):
            self.assertIn(label, page)
        self.assertNotIn(token, page)
        self.assertNotIn('Скрытый текст', page)
        self.assertNotIn('Создано приглашение', self.a.get('/tree/activity?actor=2').text)
        self.assertNotIn('Изменена карточка', self.a.get('/tree/activity?kind=access').text)
        with self.app.app_context():
            db.session.get(User, 1).password_hash = generate_password_hash('local-pass')
            db.session.commit()
        guest = self.app.test_client()
        self.assertEqual(guest.post('/login', data=dict(username='user1', password='wrong')).status_code, 200)
        self.assertEqual(guest.post('/login', data=dict(username='user1', password='local-pass')).status_code, 302)
        self.assertIn('Успешный вход', guest.get('/profile/logins').text)
        self.assertNotIn('Успешный вход', self.a.get('/tree/activity').text)
        self.assertNotIn('Успешный вход', self.b.get('/profile/logins').text)
        with self.app.app_context():
            self.assertEqual(Activity.query.filter_by(kind='login').count(), 1)

    def test_library_csrf_and_guests(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        guest = self.app.test_client()
        for path in ('/tree/activity', '/profile/logins', '/tree/encyclopedia', '/tree/favorites', '/search'):
            self.assertEqual(guest.get(path).status_code, 302)
        for path in ('/tree/encyclopedia/new', '/tree/favorites/1', '/search/open'):
            self.assertEqual(self.a.post(path, data=dict(tree_context=1)).status_code, 400)

    def questionnaire(self, person_id=None):
        data = dict(tree_context=2)
        if person_id:
            data['person_id'] = person_id
        response = self.b.post('/tree/submissions/link', data=data)
        self.assertEqual(response.status_code, 200)
        return re.search(r'https://family.test(/questionnaire/[A-Za-z0-9_-]+)', response.text)[1]

    def acceptance(self, item_id=1):
        page = self.b.get(f'/tree/submissions/{item_id}')
        self.assertEqual(page.status_code, 200)
        return dict(tree_context=2, action='accept', version=re.search(
            'name="version" value="([^"]+)"', page.text)[1])

    def test_questionnaire_no_access_single_use_and_approval(self):
        from models import FamilySubmission
        url = self.questionnaire()
        guest = self.app.test_client()
        self.assertEqual(guest.get('/tree').status_code, 302)
        page = guest.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['Referrer-Policy'], 'no-referrer')
        self.assertNotIn('Дерево 2', page.text)
        data = dict(surname='Егоров', name='Пётр', gender='M', birth_date='31.02.1990',
                    extra_info='Первая работа', tree_id=1, person_id=1, father_id=1)
        self.assertEqual(guest.post(url, data=data).status_code, 400)
        data['birth_date'] = '09.1987'
        self.assertEqual(guest.post(url, data=data).status_code, 303)
        self.assertEqual(guest.get(url).status_code, 410)
        self.assertEqual(guest.post(url, data=data).status_code, 410)
        self.assertEqual(guest.get('/tree').status_code, 302)
        self.assertNotIn('Егоров', self.b.get('/tree').text)
        self.assertIn('Егоров', self.b.get('/tree/submissions').text)
        self.assertIn('Получена анкета', self.b.get('/notifications').text)
        self.assertNotIn('Получена анкета', self.editor.get('/notifications').text)
        self.assertEqual(self.editor.get('/tree/submissions').status_code, 403)
        self.assertEqual(self.a.get('/tree/submissions/1').status_code, 404)
        decision = self.acceptance()
        self.assertEqual(self.editor.post('/tree/submissions/1', data=decision).status_code, 403)
        self.assertEqual(self.b.post('/tree/submissions/1', data=decision).status_code, 302)
        self.assertEqual(self.b.post('/tree/submissions/1', data=decision).status_code, 409)
        with self.app.app_context():
            p = Person.query.filter_by(surname='Егоров').one()
            self.assertEqual((p.tree_id, p.birth_year, p.birth_month, p.father_id), (2, 1987, 9, None))
            self.assertIsNone(FamilySubmission.query.one().answers)
            path = f'/person/{p.id}'
        self.assertIn(data['extra_info'], self.b.get(path).text)
        self.assertNotIn(data['extra_info'], self.editor.get(path).text)
        self.assertNotIn(url, self.b.get('/tree/activity').text)

    def test_questionnaire_partial_update_from_notification(self):
        from models import Notice
        url = self.questionnaire(2)
        guest = self.app.test_client()
        data = dict(name='', birth_date='', birth_city='Тверь', social_vk='Новый контакт')
        self.assertEqual(guest.post(url, data=data).status_code, 303)
        with self.app.app_context():
            self.assertEqual(db.session.get(Person, 2).birth_city, 'Омск')
            notice_id = Notice.query.filter_by(user_id=2, kind='submissions').one().id
        opened = self.b.post('/notifications/read', data=dict(id=notice_id, action='open'))
        self.assertEqual(opened.location, '/tree/submissions')
        self.assertIn('Анкета №1', self.b.get(opened.location).text)
        self.assertEqual(self.b.post('/tree/submissions/1', data=self.acceptance()).status_code, 302)
        with self.app.app_context():
            p = db.session.get(Person, 2)
            self.assertEqual((p.name, p.birth_year, p.birth_city, p.social_vk),
                             ('Алена', 1960, 'Тверь', 'Приватный профиль'))

    def test_questionnaire_duplicate_guard_and_rejection(self):
        from models import FamilySubmission
        url = self.questionnaire()
        self.app.test_client().post(url, data=dict(surname='Сомова', name='Алена', gender='F'))
        decision = self.acceptance()
        result = self.b.post('/tree/submissions/1', data=decision)
        self.assertEqual(result.status_code, 409)
        self.assertIn('Возможные дубликаты', result.text)
        self.b.post('/tree/submissions/1', data=dict(tree_context=2, action='reject'))
        with self.app.app_context():
            self.assertEqual(Person.query.count(), 4)
            self.assertEqual(FamilySubmission.query.one().status, 'rejected')
            self.assertIsNone(FamilySubmission.query.one().answers)

    def test_questionnaire_expiry_revocation_and_trash(self):
        from models import FamilySubmission
        guest = self.app.test_client()
        url = self.questionnaire(2)
        self.assertNotIn('Сомова', guest.get(url).text)
        self.assertNotIn('Омск', guest.get(url).text)
        self.assertEqual(self.b.post('/tree/submissions/1/revoke', data=dict(tree_context=2)).status_code, 302)
        self.assertEqual(guest.post(url, data=dict(name='Другое')).status_code, 410)
        url = self.questionnaire(2)
        with self.app.app_context():
            db.session.get(FamilySubmission, 2).expires_at = utc_now() - timedelta(seconds=1)
            db.session.commit()
        self.assertEqual(guest.get(url).status_code, 410)
        url = self.questionnaire(2)
        self.b.post('/person/2/delete')
        self.b.post('/person/2/restore')
        self.assertEqual(guest.get(url).status_code, 410)
        self.assertEqual(self.b.post('/tree/submissions/link', data=dict(tree_context=2, person_id=1)).status_code, 404)
        self.assertEqual(self.editor.post('/tree/submissions/link', data=dict(tree_context=2)).status_code, 403)

    def test_suggestion_and_stale_review(self):
        self.set_role('viewer')
        path = '/person/2/suggest'
        self.assertEqual(self.editor.get(path).status_code, 200)
        self.assertEqual(self.editor.post(path, data=dict(tree_context=3, name='Оля')).status_code, 409)
        self.assertEqual(self.editor.post(path, data=dict(tree_context=2, name='Алена')).status_code, 400)
        self.assertEqual(self.editor.post(path, data=dict(tree_context=2, birth_city='Суздаль')).status_code, 302)
        review = '/tree/submissions/1'
        old = self.acceptance()
        self.assertIn('Омск', self.b.get(review).text)
        self.assertIn('Суздаль', self.b.get(review).text)
        self.edit_fields(self.b,2,dict(name='Алена', surname='Сомова', birth_city='Казань'))
        self.assertEqual(self.b.post(review, data=old).status_code, 409)
        self.assertIn('Казань', self.b.get('/person/2').text)
        self.b.post(review, data=self.acceptance())
        self.assertIn('Суздаль', self.b.get('/person/2').text)
        self.assertIn('Предложенные сведения приняты', self.editor.get('/notifications').text)
        self.assertIn('Отменить правку', self.b.get('/person/2/history').text)
        with self.app.app_context():
            self.assertEqual(db.session.get(Person, 2).social_vk, 'Приватный профиль')

    def test_private_fields_and_exports(self):
        from openpyxl import load_workbook
        self.edit_fields(self.b,2,dict(surname='Сомова', name='Алена', extra_info='Тайна',
                                                social_vk='Только свои'))
        path = '/person/2/privacy'
        policy = dict(tree_context=2, notes='owner', contacts='owner')
        self.assertEqual(self.editor.get(path).status_code, 403)
        self.assertEqual(self.b.get(path).status_code, 200)
        self.assertEqual(self.b.post(path, data=dict(policy, contacts='selected', contacts_users=1)).status_code, 400)
        self.assertEqual(self.b.post(path, data=policy).status_code, 302)
        for link in ('/person/2', '/person/2/edit', '/person/2/history', '/person/2/suggest'):
            page = self.editor.get(link)
            self.assertEqual(page.status_code, 200)
            for value in ('Тайна', 'Приватный профиль', 'Только свои', 'Отменить правку'):
                self.assertNotIn(value, page.text)
        self.assertIn('Тайна', self.b.get('/person/2').text)
        self.assertIn('Найдено · 0', self.client(3).get('/search?scope=all&q=Тайна').text)
        self.assertEqual(self.editor.get('/tree/data?extra_info_search=Тайна').json['persons'], [])
        self.assertNotIn('Тайна', self.editor.get('/tree/export/gedcom').text)
        self.assertIn('Тайна', self.b.get('/tree/export/gedcom').text)
        with self.editor.get('/tree/export/excel') as response:
            cells = load_workbook(io.BytesIO(response.data)).active
            self.assertIsNone(cells['I2'].value)
        self.assertEqual(self.editor.post('/person/2/history/1/undo', data=dict(tree_context=2)).status_code, 409)
        self.assertEqual(self.editor.post('/person/2/suggest', data=dict(tree_context=2, extra_info='Другой')).status_code, 403)
        self.edit_fields(self.editor,2,dict(surname='Сомова', name='Алена', extra_info='Другой', social_vk='X'))
        with self.app.app_context():
            p = db.session.get(Person, 2)
            self.assertEqual((p.extra_info, p.social_vk), ('Тайна', 'Только свои'))

    def test_private_reader_merge_and_revocation(self):
        from models import CardPrivacy
        path = '/person/2/privacy'
        data = dict(tree_context=2, notes='selected', notes_users=3, contacts='owner')
        self.b.post(path, data=data)
        with self.app.app_context():
            db.session.get(Person, 2).extra_info = 'Тест приватности'
            db.session.add(Person(id=5, tree_id=2, surname='Сомова', name='Алена', gender='F', extra_info='Новый текст'))
            db.session.commit()
        self.assertIn('Тест приватности', self.editor.get('/person/2').text)
        self.assertNotIn('Приватный профиль', self.editor.get('/person/2').text)
        self.b.post('/person/5/privacy', data=dict(tree_context=2, notes='owner', contacts='all'))
        self.b.post('/person/merge', data=dict(primary_id=2, secondary_id=5))
        self.assertNotIn('Новый текст', self.editor.get('/person/2').text)
        self.assertIn('Новый текст', self.b.get('/person/2').text)
        self.b.post(path, data=data)
        uri = self.set_role('viewer')
        self.b.post(uri, data=dict(tree_context=2, action='revoke'))
        with self.app.app_context():
            self.assertEqual(db.session.get(CardPrivacy, 2).audiences, {'notes': [], 'contacts': []})
        self.b.post('/person/2/delete')
        self.b.post('/person/2/purge')
        with self.app.app_context():
            self.assertEqual(CardPrivacy.query.count(), 0)

    def test_questionnaire_csrf(self):
        guest = self.app.test_client()
        path = self.questionnaire(2)
        self.app.config['WTF_CSRF_ENABLED'] = True
        self.assertEqual(guest.post(path, data=dict(name='Тест')).status_code, 400)
        token = re.search(r'name="csrf_token" value="([^"]+)"', guest.get(path).text)[1]
        self.assertEqual(guest.post(path, data=dict(name='Тест', csrf_token=token)).status_code, 303)
        for url in ('/person/2/privacy', '/tree/submissions/link', '/tree/submissions/1'):
            self.assertEqual(self.b.post(url, data=dict(tree_context=2)).status_code, 400)
