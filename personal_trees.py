"""Explicit empty personal tree creation, separate from the default personal tree."""
from datetime import timedelta
import unicodedata

from activity import log_event
from models import Activity, Tree, TreePermission, User, db, utc_now


MAX_OWNED_TREES = 50
MAX_CREATIONS_PER_MINUTE = 3
CREATION_EVENT = 'Создано отдельное личное дерево'


class TreeCreationError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def normalized_name(value):
    return ' '.join(unicodedata.normalize('NFC', value).split())


def validate_name(raw):
    # Tree.name is VARCHAR(200). Reject control/format characters, not just
    # after trimming; PostgreSQL cannot store NUL and invisible names collide.
    if not raw or len(raw) > 200 or any(unicodedata.category(c).startswith('C') for c in raw):
        raise TreeCreationError('Укажите название от 1 до 200 символов без управляющих символов.')
    name = normalized_name(raw)
    if not name or len(name) > 200:
        raise TreeCreationError('Укажите название от 1 до 200 символов.')
    return name


def create_additional_tree(uid, session_user_id, raw):
    name = validate_name(raw)
    # Match the existing ensure_personal_tree serialization. In particular,
    # SQLite's SELECT FOR UPDATE is ineffective; take its writer lock first.
    if db.engine.dialect.name == 'sqlite':
        db.session.execute(db.update(User).where(User.id == uid).values(username=User.username))
        user = db.session.get(User, uid, populate_existing=True)
    else:
        user = User.query.filter_by(id=uid).populate_existing().with_for_update().one_or_none()
    if not user or not user.is_confirmed:
        raise TreeCreationError('Сначала подтвердите учётную запись.', 403)
    db.session.expire(user, ['account'])
    if not user.is_active or user.get_id() != session_user_id:
        raise TreeCreationError('Сеанс больше не действителен. Войдите заново.', 403)

    names = db.session.scalars(db.select(Tree.name).where(Tree.user_id == uid)
                              .limit(MAX_OWNED_TREES + 1)).all()
    # Do not constrain old or shared trees globally. Check duplicate submissions
    # only in this explicitly serialised creation path and only for this owner.
    if any(normalized_name(existing).casefold() == name.casefold() for existing in names):
        raise TreeCreationError('У вас уже есть дерево с таким названием. Выберите его или укажите другое название.', 409)
    if len(names) >= MAX_OWNED_TREES:
        raise TreeCreationError(f'Достигнут предел собственных деревьев ({MAX_OWNED_TREES}). Существующие деревья остаются доступны.', 409)
    recent = db.session.scalars(db.select(Activity.id).where(
        Activity.user_id == uid, Activity.kind == 'access', Activity.action == CREATION_EVENT,
        Activity.created_at >= utc_now() - timedelta(minutes=1)
    ).limit(MAX_CREATIONS_PER_MINUTE)).all()
    if len(recent) >= MAX_CREATIONS_PER_MINUTE:
        raise TreeCreationError('Слишком много новых деревьев за минуту. Повторите через минуту.', 429)

    tree = Tree(name=name, user_id=uid)
    db.session.add(tree)
    db.session.flush()
    db.session.add(TreePermission(user_id=uid, tree_id=tree.id, role='owner'))
    log_event(tree.id, 'access', CREATION_EVENT, actor=uid)
    # The caller commits both tree and owner grant (and the event) together.
    return tree.id
