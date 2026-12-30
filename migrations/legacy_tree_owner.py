"""One-revision SQLite maintenance transaction for the old single-tree schema.

Never run with the web service's connections. This is intentionally restricted
to an upgrade from 741ce1b27b90 to 64f3bc1a928d on a maintenance copy. Do not
disable foreign keys for other migrations.
"""
from contextlib import contextmanager
import os
import re
import sqlite3

import sqlalchemy as sa

PREVIOUS = '741ce1b27b90'
REVISION = '64f3bc1a928d'
MARKER = 'legacy_tree_owner_maintenance'
MAINTENANCE_ENV = 'FAMILY_LEGACY_TREE_MAINTENANCE'
_SQLITE_OLD_TABLE = (
    'create table tree(id integer not null,name varchar(200) not null,'
    'user_id integer not null,primary key(id),unique(user_id),'
    'foreign key(user_id) references user(id))'
)
_TEMP = '_tree_owner_64f3bc1a928d'


def _normalized_ddl(sql):
    sql = re.sub(r'"(tree|id|name|user_id|user)"', r'\1', sql, flags=re.I)
    sql = ' '.join(sql.lower().split())
    return re.sub(r'\s*([(),])\s*', r'\1', sql)


def sqlite_owner_indexes(driver):
    """Only unconditional UNIQUE indexes whose sole key is user_id."""
    result = []
    for _, name, unique, origin, partial in driver.execute("PRAGMA index_list('tree')"):
        if not unique or partial:
            continue
        columns = driver.execute('SELECT name FROM pragma_index_info(?) ORDER BY seqno', (name,)).fetchall()
        if columns == [('user_id',)]:
            result.append((name, origin))
    return result


def _version(driver):
    if not driver.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'").fetchone():
        return []
    return driver.execute('SELECT version_num FROM alembic_version').fetchall()


def _validate_database(driver):
    # No family contents/identifiers in diagnostics.
    if driver.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise RuntimeError('Legacy tree migration: foreign key violations; repair and verify a backup first.')
    if driver.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise RuntimeError('Legacy tree migration: database integrity check failed; keep the original backup.')


@contextmanager
def maintenance_connection(connection, destination):
    """Atomically cover both the SQLite rebuild and alembic_version update."""
    if connection.dialect.name != 'sqlite' or destination != REVISION:
        yield
        return
    driver = connection.connection.driver_connection
    if not isinstance(driver, sqlite3.Connection):
        raise RuntimeError('Legacy tree migration requires the standard SQLite driver.')
    if _version(driver) != [(PREVIOUS,)] or not sqlite_owner_indexes(driver):
        yield
        return
    if os.getenv(MAINTENANCE_ENV) != '1':
        raise RuntimeError('Legacy tree migration requires a verified offline backup copy and '
                           f'{MAINTENANCE_ENV}=1 for that migration process only.')
    if connection.in_transaction() or driver.in_transaction:
        raise RuntimeError('Legacy tree migration requires a separate maintenance transaction.')

    try:
        # SQLite ignores this PRAGMA inside a transaction. Verify before BEGIN.
        driver.execute('PRAGMA foreign_keys=OFF')
        if driver.execute('PRAGMA foreign_keys').fetchone() != (0,):
            raise RuntimeError('Legacy tree migration could not suspend foreign keys on maintenance connection.')
        with connection.begin():
            connection.exec_driver_sql('BEGIN IMMEDIATE')
            if not driver.in_transaction or _version(driver) != [(PREVIOUS,)]:
                raise RuntimeError('Legacy tree migration: unexpected revision or transaction state.')
            _validate_database(driver)
            connection.info[MARKER] = True
            try:
                yield
                # Refuse to commit a stamp, incomplete upgrade, or partial change.
                if _version(driver) != [(REVISION,)] or sqlite_owner_indexes(driver):
                    raise RuntimeError('Legacy tree migration did not complete its exact revision.')
                _validate_database(driver)
            finally:
                connection.info.pop(MARKER, None)
    finally:
        try:
            if driver.in_transaction:
                driver.rollback()
            driver.execute('PRAGMA foreign_keys=ON')
            if driver.execute('PRAGMA foreign_keys').fetchone() != (1,):
                raise RuntimeError('Legacy tree migration could not restore foreign key enforcement.')
        except BaseException:
            connection.invalidate()
            raise


def upgrade_sqlite(connection):
    driver = connection.connection.driver_connection
    owners = sqlite_owner_indexes(driver)
    if not owners:
        return
    if not connection.info.get(MARKER) or not driver.in_transaction or driver.execute(
            'PRAGMA foreign_keys').fetchone() != (0,):
        raise RuntimeError(
            'Legacy tree migration needs its own offline SQLite maintenance transaction. '
            f'Upgrade a backup copy to {PREVIOUS} first, then separately to {REVISION}.'
        )
    # This is the exact historical table from the old Flask model with
    # unique=True on user_id. Refuse all unknown shapes instead of re-creating
    # them with current model metadata and silently dropping custom constraints.
    ddl = driver.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tree'").fetchone()
    if owners != [('sqlite_autoindex_tree_1', 'u')] or not ddl or _normalized_ddl(ddl[0]) != _normalized_ddl(_SQLITE_OLD_TABLE):
        raise RuntimeError('Legacy tree migration: unrecognized owner constraint/table schema; no changes made.')
    if driver.execute('SELECT 1 FROM sqlite_master WHERE name=?', (_TEMP,)).fetchone():
        raise RuntimeError('Legacy tree migration: reserved temporary object already exists; no changes made.')

    # Explicit, unrelated indexes and triggers retain their original definitions.
    dependent_sql = driver.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE tbl_name='tree' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY type, name"
    ).fetchall()
    # Do not use ALTER TABLE RENAME on the original: it would rewrite references.
    # Do not use DROP TABLE with FK ON: CASCADE and SET NULL may mutate child rows.
    driver.execute(
        f'CREATE TABLE "{_TEMP}" (id INTEGER NOT NULL, name VARCHAR(200) NOT NULL, '
        'user_id INTEGER NOT NULL, PRIMARY KEY (id), FOREIGN KEY(user_id) REFERENCES "user"(id))'
    )
    driver.execute(f'INSERT INTO "{_TEMP}" (id,name,user_id) SELECT id,name,user_id FROM tree')
    for lhs, rhs in (('tree', _TEMP), (_TEMP, 'tree')):
        if driver.execute(f'SELECT id,name,user_id FROM "{lhs}" EXCEPT '
                          f'SELECT id,name,user_id FROM "{rhs}"').fetchone() is not None:
            raise RuntimeError('Legacy tree migration: tree copy differs from original.')
    if driver.execute('SELECT count(*) FROM tree').fetchone() != driver.execute(
            f'SELECT count(*) FROM "{_TEMP}"').fetchone():
        raise RuntimeError('Legacy tree migration: tree row count changed.')
    driver.execute('DROP TABLE tree')
    driver.execute(f'ALTER TABLE "{_TEMP}" RENAME TO tree')
    for _, _, sql in dependent_sql:
        driver.execute(sql)
    recreated = driver.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE tbl_name='tree' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY type, name"
    ).fetchall()
    if recreated != dependent_sql:
        raise RuntimeError('Legacy tree migration: an unrelated schema object changed.')


def upgrade_postgres(connection):
    # PostgreSQL can drop just the legacy owner uniqueness without any table
    # rebuild. Do not drop dependent constraints or unrelated indexes (no CASCADE).
    inspector = sa.inspect(connection)
    owner_constraints = [item for item in inspector.get_unique_constraints('tree')
                         if item['column_names'] == ['user_id']]
    owner_indexes = [item for item in inspector.get_indexes('tree')
                     if item['unique'] and item.get('column_names') == ['user_id']
                     and not item.get('duplicates_constraint')
                     and item.get('dialect_options', {}).get('postgresql_where') is None]
    if len(owner_constraints) > 1 or owner_indexes:
        raise RuntimeError('Legacy tree migration: unrecognized PostgreSQL owner index; no changes made.')
    if owner_constraints:
        name = owner_constraints[0]['name']
        if not name:
            raise RuntimeError('Legacy tree migration: owner constraint has no name.')
        quoted = connection.dialect.identifier_preparer.quote(name)
        connection.exec_driver_sql(f'ALTER TABLE tree DROP CONSTRAINT {quoted}')
