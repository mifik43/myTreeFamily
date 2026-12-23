from pathlib import Path
from flask import session, current_app
from flask_login import current_user
from models import Person, db, GeoCache
import requests


ROLE_NAMES = {
    'viewer': 'Только просмотр',
    'contributor': 'Добавление',
    'author': 'Свои записи',
    'editor': 'Полный доступ',
}


def available_permissions():
    return [p for p in current_user.tree_permissions
            if (p.role in ROLE_NAMES or p.role == 'owner') and p.tree
            and (p.role != 'owner' or p.tree.user_id == current_user.id)]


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
