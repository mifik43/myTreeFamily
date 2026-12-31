import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))


def local_secret(directory):
    # Один и тот же ключ после перезапуска и при одновременном запуске нескольких процессов.
    path = Path(directory) / 'secret_key'
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, mode='w') as tmp:
            tmp.write(secrets.token_hex(32))
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    value = path.read_text().strip()
    if not value:
        raise RuntimeError('Пустой файл instance/secret_key. Задайте SECRET_KEY в .env.')
    return value


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or local_secret(Path(__file__).parent / 'instance')
    SESSION_COOKIE_NAME = 'mytreefamily_session'
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_HTTPONLY = True
    if os.environ.get('WTF_CSRF_SECRET_KEY'):
        WTF_CSRF_SECRET_KEY = os.environ['WTF_CSRF_SECRET_KEY']
    WTF_CSRF_TIME_LIMIT = 3600
    basedir = os.path.abspath(os.path.dirname(__file__))
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL',
                                             'sqlite:///' + os.path.join(basedir, 'genealogy.db'))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_size': int(os.environ.get('DB_POOL_SIZE', 20)),
        'max_overflow': int(os.environ.get('DB_MAX_OVERFLOW', 40)),
        'pool_recycle': int(os.environ.get('DB_POOL_RECYCLE', 300)),
        'pool_pre_ping': os.environ.get('DB_POOL_PRE_PING', 'true').lower() == 'true',
        'pool_timeout': int(os.environ.get('DB_POOL_TIMEOUT', 30)),
    }
    YANDEX_MAPS_API_KEY = os.environ.get('YANDEX_MAPS_API_KEY')

    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.yandex.ru')
    MAIL_USE_SSL = os.environ.get('MAIL_USE_SSL', 'false').lower() in ('true', '1')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 465 if MAIL_USE_SSL else 587))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', str(not MAIL_USE_SSL)).lower() in ('true', '1')
    MAIL_TIMEOUT = int(os.environ.get('MAIL_TIMEOUT', 10))
    MAIL_ADMIN_IDS = {int(v.strip()) for v in os.environ.get('MAIL_ADMIN_IDS', '').split(',') if v.strip()}
    PUBLIC_BASE_URL = os.environ.get('PUBLIC_BASE_URL', 'http://127.0.0.1:5001').rstrip('/')
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER') or MAIL_USERNAME or 'noreply@localhost'
    MAIL_SUPPRESS_SEND = os.environ.get('MAIL_SUPPRESS_SEND', 'true').lower() not in ('false', '0')
    DEVELOPER_FEEDBACK_TO = os.environ.get('DEVELOPER_FEEDBACK_TO', '').strip()
    DEVELOPER_FEEDBACK_RATE_FILE = os.environ.get('DEVELOPER_FEEDBACK_RATE_FILE', '')
    SITE_ADMIN_IDS = {int(v.strip()) for v in os.environ.get('SITE_ADMIN_IDS', '').split(',') if v.strip()}
    # The inspection permission is independent of ordinary site administration.
    SITE_TREE_INSPECTOR_EMAIL = os.environ.get('SITE_TREE_INSPECTOR_EMAIL', '').strip()
    FAMILY_TIMEZONE = os.environ.get('FAMILY_TIMEZONE', 'Europe/Moscow')
    DOCUMENT_LIMIT = 20 * 1024 * 1024
    AUDIO_LIMIT = 50 * 1024 * 1024
