from dataclasses import dataclass
from pathlib import Path
from flask import session, current_app, has_request_context, request
from flask_login import current_user
from models import Person, db, GeoCache, Tree, TreePermission, User
import requests


ROLE_NAMES = {
    'viewer': 'Только просмотр',
    'contributor': 'Добавление',
    'author': 'Свои записи',
    'editor': 'Полный доступ',
}


@dataclass(frozen=True)
class TreeAccess:
    tree: Tree
    role: str

    @property
    def tree_id(self):
        return self.tree.id


def available_permissions():
    """Ownership is authoritative; shared trees require explicit valid grants.

    Legacy imports can have a Tree.user_id without a corresponding owner
    permission. Never hide that tree or treat an owner grant for somebody
    else's tree as access. Duplicate shared grants resolve conservatively.
    """
    if not current_user.is_authenticated:
        return []
    uid = current_user.id
    cache = request.environ if has_request_context() else {}
    key = 'mytreefamily.permissions'
    cached = cache.get(key)
    if cached and cached[0] == uid:
        return cached[1]
    owned = {tree.id: TreeAccess(tree, 'owner') for tree in Tree.query.filter_by(user_id=uid).order_by(Tree.id)}
    shared = {}
    rank = {role: index for index, role in enumerate(ROLE_NAMES)}
    for permission in current_user.tree_permissions:
        if not permission.tree or permission.tree_id in owned or permission.role not in ROLE_NAMES:
            continue
        existing = shared.get(permission.tree_id)
        if existing is None or rank[permission.role] < rank[existing.role]:
            shared[permission.tree_id] = TreeAccess(permission.tree, permission.role)
    result = [*owned.values(), *shared.values()]
    cache[key] = (uid, result)
    return result


def ensure_personal_tree(user):
    """Create at most one default private tree, or return an existing owned one."""
    uid = user.id
    if db.engine.dialect.name == 'sqlite':
        # SQLite has no SELECT FOR UPDATE; take its writer lock before checking.
        db.session.execute(db.update(User).where(User.id == uid).values(username=User.username))
    else:
        User.query.filter_by(id=uid).with_for_update().one()
    tree = Tree.query.filter_by(user_id=uid).order_by(Tree.id).first()
    if tree:
        return tree
    tree = Tree(name=f'Род {user.surname}' if user.surname else 'Моё дерево', user_id=uid)
    db.session.add(tree)
    db.session.flush()
    db.session.add(TreePermission(user_id=uid, tree_id=tree.id, role='owner'))
    if user.surname and user.name and user.gender in ('M', 'F'):
        db.session.add(Person(tree_id=tree.id, surname=user.surname, name=user.name,
                              gender=user.gender, patronymic=user.patronymic, maiden_name=user.maiden_name))
    return tree


def tree_role(tree):
    if not tree:
        return None
    if tree.user_id == current_user.id:
        return 'owner'
    return next((p.role for p in available_permissions() if p.tree_id == tree.id), None)


def get_active_tree():
    if not current_user.is_authenticated:
        return None
    tree_id = session.get('active_tree_id')
    permissions = available_permissions()
    for perm in permissions:
        if perm.tree_id == tree_id:
            return perm.tree
    if permissions:
        session['active_tree_id'] = permissions[0].tree_id
        return permissions[0].tree
    session.pop('active_tree_id', None)
    return None


def get_active_persons(tree_id=None):
    """Возвращает запрос, исключающий мягко удалённых персон."""
    q = Person.query.filter(Person.deleted_at == None)
    if tree_id is not None:
        q = q.filter(Person.tree_id == tree_id)
    return q


def upload_folder():
    return Path(current_app.config.get('UPLOAD_FOLDER') or Path(current_app.instance_path) / 'uploads')


def geocode(place_name):
    """Геокодирует название места через Яндекс.Геокодер, используя кеш."""
    if not place_name:
        return None, None

    cached = GeoCache.query.filter_by(place_name=place_name).first()
    if cached:
        return cached.latitude, cached.longitude

    api_key = current_app.config.get('YANDEX_MAPS_API_KEY')
    if not api_key:
        return None, None

    url = 'https://geocode-maps.yandex.ru/1.x/'
    params = {
        'apikey': api_key,
        'geocode': place_name,
        'format': 'json',
        'results': 1,
        'lang': 'ru_RU',
    }
    try:
        resp = requests.get(url, params=params, timeout=5)
        data = resp.json()
        geo_collection = data.get('response', {}).get('GeoObjectCollection', {})
        features = geo_collection.get('featureMember', [])
        if features:
            pos_str = features[0]['GeoObject']['Point']['pos']
            lon, lat = pos_str.split()  # у Яндекса порядок: долгота широта
            lat, lon = float(lat), float(lon)
            cache_entry = GeoCache(place_name=place_name, latitude=lat, longitude=lon)
            db.session.add(cache_entry)
            db.session.commit()
            return lat, lon
    except Exception:
        pass
    return None, None


def document_folder():
    return Path(current_app.config.get('DOCUMENT_FOLDER') or Path(current_app.instance_path) / 'documents')


def memory_folder():
    return Path(current_app.config.get('AUDIO_FOLDER') or Path(current_app.instance_path) / 'audio')
