import socket
import click
from flask import Flask, Request, current_app, request, render_template, session, url_for, redirect
from flask_wtf.csrf import CSRFError
from sqlalchemy import event
from sqlalchemy.orm import selectinload
from config import Config
from models import db, User, TreePermission
from flask_login import LoginManager
from flask_migrate import Migrate
from extensions import csrf, mail


class FamilyRequest(Request):
    @property
    def max_content_length(self):
        default = super().max_content_length
        if self.endpoint in ('forms.answer', 'forms.suggest'):
            return min(default or 131072, 131072)
        if self.endpoint not in ('documents.edit', 'gallery.upload', 'memories.index'):
            return default
        # До разбора multipart и проверки CSRF оставляем место для полей формы.
        key = 'AUDIO_LIMIT' if self.endpoint == 'memories.index' else 'DOCUMENT_LIMIT'
        limit = current_app.config[key] + 1024 * 1024
        return min(default, limit) if default is not None else limit


def get_local_ip():
    """Получает локальный IP-адрес для доступа по сети"""
    try:
        # Создаем временное соединение чтобы определить IP
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        return ip
    except OSError:
        return "не удалось определить"


def create_app(config=None):
    app = Flask(__name__)
    app.request_class = FamilyRequest
    app.config.from_object(Config)
    if config:
        app.config.update(config)
    if app.config['SQLALCHEMY_DATABASE_URI'] in ('sqlite://', 'sqlite:///:memory:'):
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {}
    db.init_app(app)
    mail.init_app(app)
    Migrate(app, db)
    csrf.init_app(app)

    @app.after_request
    def prevent_stale_forms(response):
        if request.endpoint != 'static' and (response.mimetype == 'text/html' or request.endpoint == 'auth.login_session'):
            response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.errorhandler(CSRFError)
    def csrf_failure(error):
        # Не журналируем cookie, токены, URL с секретами и содержимое полей.
        has_cookie = app.config['SESSION_COOKIE_NAME'] in request.cookies
        has_token = app.config['WTF_CSRF_FIELD_NAME'] in session
        app.logger.warning('CSRF endpoint=%s cookie=%s session_token=%s reason=%s',
                           request.endpoint, has_cookie, has_token, error.description)
        if request.endpoint == 'auth.login':
            return render_template('login.html', retry=True, missing_cookie=not has_cookie), 400
        if request.is_json:
            return {'error': 'Обновите страницу и повторите действие.'}, 400
        return render_template('csrf_error.html'), 400

    @app.get('/favicon.ico')
    def favicon():
        return redirect(url_for('static', filename='icons/tree.svg'))

    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'

    @login_manager.user_loader
    def load_user(user_id):
        uid = user_id.partition('.')[0]
        if not uid.isdecimal() or len(uid) > 18:
            return None
        user = db.session.get(User, int(uid), options=[
            selectinload(User.tree_permissions).joinedload(TreePermission.tree)
        ])
        if user and user.is_active and user.get_id() == user_id:
            return user

    from backups import backup, restore_backup
    app.cli.add_command(backup)
    app.cli.add_command(restore_backup)

    from activity import activity_bp
    from library import library_bp
    from search import search_bp
    from access import access_bp, check_access
    from auth import auth_bp
    from accounts import accounts_bp
    from administration import admin_bp
    from documents import documents_bp
    from occasions import occasions_bp
    from gallery import gallery_bp
    from journeys import journeys_bp
    from memories import memories_bp
    from heritage import heritage_bp
    from hub import hub_bp
    from notifications import notices_bp
    from mailing import mail_bp
    from main import main_bp
    from person_routes import person_bp
    from relationship_routes import rel_bp
    from confirm_routes import confirm_bp
    from submissions import forms_bp

    app.before_request(check_access)
    app.register_blueprint(access_bp)
    app.register_blueprint(library_bp)
    app.register_blueprint(search_bp)
    app.register_blueprint(activity_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(accounts_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(documents_bp)
    app.register_blueprint(occasions_bp)
    app.register_blueprint(gallery_bp)
    app.register_blueprint(journeys_bp)
    app.register_blueprint(memories_bp)
    app.register_blueprint(heritage_bp)
    app.register_blueprint(hub_bp)
    app.register_blueprint(notices_bp)
    app.register_blueprint(mail_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(person_bp)
    app.register_blueprint(rel_bp)
    app.register_blueprint(confirm_bp)
    app.register_blueprint(forms_bp)

    @app.cli.command('confirm-user')
    @click.argument('username')
    def confirm_user(username):
        """Подтвердить локальную учётную запись при отключённой почте."""
        if not app.config['MAIL_SUPPRESS_SEND']:
            raise click.ClickException('Используйте подтверждение по почте.')
        user = User.query.filter_by(username=username).first()
        if user is None:
            raise click.ClickException('Пользователь не найден.')
        user.is_confirmed = True
        user.confirmation_token = None
        db.session.commit()
        click.echo('Учётная запись подтверждена.')

    with app.app_context():
        if db.engine.dialect.name == 'sqlite':
            @event.listens_for(db.engine, 'connect')
            def enable_foreign_keys(connection, _):
                connection.execute('PRAGMA foreign_keys=ON')
        db.create_all()

    return app

if __name__ == '__main__':
    app = create_app()
    local_ip = get_local_ip()
    print(f" * Локальный IP: {local_ip}")
    app.run(
        host='0.0.0.0',   # Доступ со всех интерфейсов
        port=5001,        # Порт 5000 занят Pi Control
        threaded=True     # Для обработки нескольких запросов одновременно
    )
