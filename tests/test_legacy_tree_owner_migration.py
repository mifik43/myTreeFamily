"""Rehearse the production-era single-owner constraint without real family data."""
from pathlib import Path
import re
import sqlite3

import pytest
from flask_migrate import upgrade, downgrade
from sqlalchemy import exc, inspect

from migrations.legacy_tree_owner import MAINTENANCE_ENV, PREVIOUS, REVISION, sqlite_owner_indexes
from models import db
from test_additional_personal_tree import additional_app, browser, create, upload

MIGRATIONS = str(Path(__file__).resolve().parents[1] / 'migrations')
LEGACY_TREE_DDL = '''CREATE TABLE tree (
    id INTEGER NOT NULL,
    name VARCHAR(200) NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (user_id),
    FOREIGN KEY(user_id) REFERENCES user (id)
)'''
# Match the historical activity FK actions from the reported schema. Do not
# recreate this or any other referencing table in the actual migration.
LEGACY_ACTIVITY_DDL = '''CREATE TABLE activity (
    id INTEGER NOT NULL PRIMARY KEY, tree_id INTEGER, user_id INTEGER NOT NULL,
    person_id INTEGER, kind VARCHAR(24) NOT NULL, action VARCHAR(250) NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY(tree_id) REFERENCES tree(id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES user(id) ON DELETE SET NULL,
    FOREIGN KEY(person_id) REFERENCES person(id) ON DELETE SET NULL
)'''


def migrate(app, revision='head'):
    with app.app_context():
        db.session.remove()
        upgrade(directory=MIGRATIONS, revision=revision)


def sqlite_path(app):
    return app.config['SQLALCHEMY_DATABASE_URI'].removeprefix('sqlite:///')


def seed_all_references(connection):
    # Every current direct FK to tree is populated; the historical Activity
    # SET NULL and GedcomImportReceipt CASCADE are especially important.
    statements = [
        "INSERT INTO activity(id,tree_id,user_id,person_id,kind,action,created_at) VALUES(10,1,1,1,'test','old event','2020-01-01')",
        "INSERT INTO person(id,tree_id,surname,name,gender,father_id) VALUES(2,1,'S','Child','M',1)",
        "INSERT INTO sibling_link(person1_id,person2_id,relation_type,tree_id) VALUES(1,2,'sibling',1)",
        "INSERT INTO mail_batch(id,sender_id,tree_id,subject,created_at,total) VALUES('batch',1,1,'S','2020-01-01',1)",
        "INSERT INTO identity(user_id,tree_id,person_id) VALUES(1,1,1)",
        "INSERT INTO greeting_text(tree_id,birthday,anniversary) VALUES(1,'B','A')",
        "INSERT INTO document(tree_id,uploader_id,filename,title,category,private,created_at) VALUES(1,1,'doc.dat','D','test',1,'2020-01-01')",
        "INSERT INTO notice(user_id,tree_id,person_id,kind,subject,body,created_at) VALUES(1,1,1,'test','S','B','2020-01-01')",
        "INSERT INTO story(tree_id,title,body,year) VALUES(1,'Story','B',2020)",
        "INSERT INTO graph_position(user_id,tree_id,person_id,x,y) VALUES(1,1,1,50,100)",
        "INSERT INTO news_post(tree_id,author_id,title,body,created_at) VALUES(1,1,'N','B','2020-01-01')",
        "INSERT INTO album(tree_id,title) VALUES(1,'A')",
        "INSERT INTO article(tree_id,editor_id,title,category,body,source,updated_at) VALUES(1,1,'A','test','B','','2020-01-01')",
        "INSERT INTO favorite(user_id,tree_id,person_id,created_at) VALUES(1,1,1,'2020-01-01')",
        "INSERT INTO family_submission(tree_id,person_id,author_id,status,created_at) VALUES(1,1,1,'open','2020-01-01')",
        "INSERT INTO gedcom_import_receipt(tree_id,digest,imported_at,person_count) VALUES(1,'test','2020-01-01',1)",
        "INSERT INTO document_people(document_id,person_id) VALUES(1,1)",
        "INSERT INTO story_people(story_id,person_id) VALUES(1,1)",
        "INSERT INTO article_people(article_id,person_id) VALUES(1,1)",
    ]
    for sql in statements:
        connection.execute(sql)


def setup_legacy_sqlite(app):
    migrate(app, PREVIOUS)
    with app.app_context():
        db.engine.dispose()
    with sqlite3.connect(sqlite_path(app)) as connection:
        assert connection.execute('PRAGMA foreign_keys').fetchone() == (0,)
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('CREATE TABLE saved_tree AS SELECT * FROM tree')
        connection.execute('DROP TABLE tree')
        connection.execute(LEGACY_TREE_DDL)
        connection.execute('INSERT INTO tree SELECT * FROM saved_tree')
        connection.execute('DROP TABLE saved_tree')
        connection.execute('DROP TABLE activity')
        connection.execute(LEGACY_ACTIVITY_DDL)
        connection.execute('CREATE INDEX ix_activity_user_id_id ON activity(user_id,id)')
        connection.execute('CREATE INDEX ix_activity_tree_id_id ON activity(tree_id,id)')
        connection.execute('CREATE INDEX fixture_tree_name ON tree(name)')
        connection.execute('CREATE UNIQUE INDEX fixture_tree_owner_name ON tree(user_id,name)')
        connection.execute('CREATE TABLE fixture_tree_trigger_log(tree_id INTEGER NOT NULL)')
        connection.execute('CREATE TRIGGER fixture_tree_insert AFTER INSERT ON tree BEGIN '
                           'INSERT INTO fixture_tree_trigger_log VALUES (NEW.id); END')
        seed_all_references(connection)
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
        # Assert every direct tree FK table has rows (no vacuous cascade test).
        referring = [t for (t,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                     if any(fk[2] == 'tree' for fk in connection.execute(f'PRAGMA foreign_key_list("{t}")'))]
        assert len(referring) >= 17
        for table in referring:
            assert connection.execute(f'SELECT count(*) FROM "{table}" WHERE tree_id=1').fetchone()[0] >= 1
        assert sqlite_owner_indexes(connection) == [('sqlite_autoindex_tree_1','u')]


def sqlite_snapshot(path):
    with sqlite3.connect(path) as connection:
        schema = connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()
        tables = [r[1] for r in schema if r[0]=='table']
        rows = {name: connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                for name in tables}
        foreign_keys = {name: connection.execute(f'PRAGMA foreign_key_list("{name}")').fetchall()
                        for name in tables}
        return schema, rows, foreign_keys


def assert_fk_enabled(app):
    with app.app_context(), db.engine.connect() as conn:
        assert conn.exec_driver_sql('PRAGMA foreign_keys').scalar() == 1
        assert conn.exec_driver_sql('PRAGMA foreign_key_check').fetchall() == []
        assert conn.exec_driver_sql('PRAGMA integrity_check').fetchall() == [('ok',)]


def test_legacy_reproduces_failure_and_preserves_every_record(additional_app, tmp_path, monkeypatch):
    app=additional_app
    if not app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:'):
        with app.app_context():
            # PostgreSQL keeps the original schema and uses its named constraint.
            migrate(app, PREVIOUS)
            with db.engine.begin() as conn:
                conn.exec_driver_sql('ALTER TABLE tree ADD CONSTRAINT tree_user_id_key UNIQUE (user_id)')
                conn.exec_driver_sql('CREATE UNIQUE INDEX fixture_tree_owner_name ON tree(user_id,name)')
            # Preserve the original real PostgreSQL rows and all FK metadata.
            with db.engine.connect() as conn:
                original = {t:conn.exec_driver_sql(f'SELECT * FROM "{t}"').fetchall()
                            for t in ('tree','tree_permission','person','invite')}
                fks = inspect(conn).get_foreign_keys('tree')
        owner=browser(app,1,1)
        assert create(owner,'Separate').status_code==409
        migrate(app)
        with app.app_context(), db.engine.connect() as conn:
            assert inspect(conn).get_foreign_keys('tree')==fks
            assert not [u for u in inspect(conn).get_unique_constraints('tree') if u['column_names']==['user_id']]
            assert any(i['name']=='fixture_tree_owner_name' for i in inspect(conn).get_indexes('tree'))
            for t, rows in original.items():
                assert rows==conn.exec_driver_sql(f'SELECT * FROM "{t}"').fetchall()
        assert create(owner,'Separate').status_code==302
        return

    setup_legacy_sqlite(app)
    original_path = sqlite_path(app)
    # First reproduce actual 3ea185 error on untouched old schema.
    owner=browser(app,1,1)
    assert owner.get('/tree/new').status_code==200  # settle normal last-seen bookkeeping
    original=sqlite_snapshot(original_path)
    response=create(owner,'Separate')
    assert response.status_code==409 and 'Создание не завершено' in response.text
    assert sqlite_snapshot(original_path)==original

    # Rehearse on an isolated SQLite online-backup copy, not the live fixture.
    copied=tmp_path/'maintenance-copy.db'
    with sqlite3.connect(original_path) as source, sqlite3.connect(copied) as destination:
        source.backup(destination)
    assert sqlite_snapshot(copied)==original
    from app import create_app
    staging=create_app(dict(app.config, SQLALCHEMY_DATABASE_URI='sqlite:///'+str(copied)))
    # Guard accidental ordinary db upgrade against a legacy database.
    monkeypatch.delenv(MAINTENANCE_ENV, raising=False)
    with pytest.raises(SystemExit) as blocked:
        migrate(staging)
    assert blocked.value.code==1
    assert sqlite_snapshot(copied)==original
    monkeypatch.setenv(MAINTENANCE_ENV, '1')
    migrate(staging, REVISION)
    assert_fk_enabled(staging)
    after=sqlite_snapshot(copied)
    assert original[1].keys()==after[1].keys()
    assert original[2]==after[2]  # every FK action and target remains identical
    assert after[1]['alembic_version']==[(REVISION,)]
    for table in original[1]:
        if table!='alembic_version':
            assert after[1][table]==original[1][table], table
    assert [r for r in original[0] if r[1] not in ('tree','sqlite_autoindex_tree_1')]==[
        r for r in after[0] if r[1]!='tree']
    assert sqlite_snapshot(original_path)==original
    migrate(staging)  # idempotent
    assert sqlite_snapshot(copied)==after
    client=browser(staging,1,1)
    assert create(client,'Separate').status_code==302
    new_id=None
    with staging.app_context(), db.engine.connect() as conn:
        new_id=conn.exec_driver_sql("SELECT id FROM tree WHERE name='Separate'").scalar()
        assert new_id!=1
        assert conn.exec_driver_sql('SELECT user_id,role FROM tree_permission WHERE tree_id=?',(new_id,)).fetchall()==[(1,'owner')]
        assert conn.exec_driver_sql('SELECT tree_id FROM fixture_tree_trigger_log').fetchall()==[(new_id,)]
        assert conn.exec_driver_sql('SELECT count(*) FROM person WHERE tree_id=?',(new_id,)).scalar()==0
        assert conn.exec_driver_sql('PRAGMA foreign_keys').scalar()==1
    with staging.app_context(), pytest.raises(exc.IntegrityError):
        with db.engine.begin() as conn:
            conn.exec_driver_sql("INSERT INTO tree_permission(user_id,tree_id,role) VALUES(1,9999,'owner')")
    preview=upload(client,new_id,'preview')
    assert preview.status_code==200
    token=re.search(r'name="preview_token" value="([^"]+)"',preview.text)[1]
    assert upload(client,new_id,'confirm',token).status_code==302
    assert upload(client,new_id,'confirm',token).status_code==409
    with staging.app_context(), db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT count(*) FROM person WHERE tree_id=?',(new_id,)).scalar()==2
        assert conn.exec_driver_sql('SELECT count(*) FROM person WHERE tree_id=1').scalar()==2
        assert conn.exec_driver_sql('SELECT count(*) FROM gedcom_import_receipt WHERE tree_id=?',(new_id,)).scalar()==1
        assert conn.exec_driver_sql('SELECT count(*) FROM gedcom_import_receipt WHERE tree_id=1').scalar()==1
    assert browser(staging,2,1).post('/tree/switch',data={'tree_id':new_id}).status_code==403
    assert sqlite_snapshot(original_path)==original


def test_fresh_noop_and_rollback_refusal(additional_app, monkeypatch):
    app=additional_app
    monkeypatch.delenv(MAINTENANCE_ENV, raising=False)
    migrate(app, PREVIOUS)
    is_sqlite=app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:')
    before=sqlite_snapshot(sqlite_path(app)) if is_sqlite else None
    migrate(app)
    assert create(browser(app,1,1),'Another').status_code==302
    if is_sqlite:
        assert_fk_enabled(app)
        assert before[0]==sqlite_snapshot(sqlite_path(app))[0]
    with app.app_context():
        with pytest.raises(SystemExit) as blocked:
            downgrade(directory=MIGRATIONS, revision=PREVIOUS)
        assert blocked.value.code==1
        with db.engine.connect() as conn:
            assert conn.exec_driver_sql('SELECT version_num FROM alembic_version').scalar()==REVISION


@pytest.mark.parametrize('fault', ['revision_write', 'unknown_schema', 'foreign_key_violation'])
def test_sqlite_failure_rolls_back_all_schema_and_data(additional_app, fault, monkeypatch):
    app=additional_app
    if not app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:'):
        pytest.skip('SQLite rebuild fault only')
    setup_legacy_sqlite(app)
    path=sqlite_path(app)
    with sqlite3.connect(path) as conn:
        if fault=='revision_write':
            # Alembic updates the version only after the actual DDL copy/drop.
            conn.execute("CREATE TRIGGER fixture_stop_version BEFORE UPDATE ON alembic_version "
                         "BEGIN SELECT RAISE(ABORT,'synthetic revision failure'); END")
        elif fault=='unknown_schema':
            conn.execute("ALTER TABLE tree ADD COLUMN extra_fixture TEXT")
        else:
            conn.execute("INSERT INTO tree_permission(user_id,tree_id,role) VALUES(1,9999,'owner')")
    before=sqlite_snapshot(path)
    monkeypatch.setenv(MAINTENANCE_ENV,'1')
    expected=exc.IntegrityError if fault=='revision_write' else SystemExit
    with pytest.raises(expected):
        migrate(app)
    assert sqlite_snapshot(path)==before
    with app.app_context(), db.engine.connect() as conn:
        assert conn.exec_driver_sql('PRAGMA foreign_keys').scalar()==1
        assert conn.exec_driver_sql('SELECT version_num FROM alembic_version').scalar()==PREVIOUS

def test_fresh_upgrade_direct_to_head(additional_app, monkeypatch):
    monkeypatch.delenv(MAINTENANCE_ENV, raising=False)
    app=additional_app
    migrate(app)  # all revisions from an unversioned, current-model database
    assert create(browser(app,1,1),'Second tree').status_code==302
    with app.app_context(), db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT version_num FROM alembic_version').scalar()==REVISION


def test_postgres_does_not_cascade_dependent_unique_constraint(additional_app):
    app=additional_app
    if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:'):
        pytest.skip('PostgreSQL constraint rollback only')
    migrate(app, PREVIOUS)
    with app.app_context(), db.engine.begin() as conn:
        conn.exec_driver_sql('ALTER TABLE tree ADD CONSTRAINT tree_user_id_key UNIQUE (user_id)')
        conn.exec_driver_sql('CREATE TABLE fixture_owner_ref (owner_id INTEGER REFERENCES tree(user_id))')
        conn.exec_driver_sql('INSERT INTO fixture_owner_ref VALUES (1)')
    with pytest.raises(exc.DBAPIError):
        migrate(app)
    with app.app_context(), db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT version_num FROM alembic_version').scalar()==PREVIOUS
        assert ('tree_user_id_key', ['user_id']) in [(u['name'],u['column_names'])
                                                     for u in inspect(conn).get_unique_constraints('tree')]
        assert conn.exec_driver_sql('SELECT owner_id FROM fixture_owner_ref').fetchall()==[(1,)]
        assert inspect(conn).get_foreign_keys('fixture_owner_ref')[0]['referred_columns']==['user_id']
