import smtplib
import ssl
from urllib.parse import urlsplit

from flask import current_app, g, request
from flask_mail import Connection, Mail
from flask_wtf.csrf import CSRFError, CSRFProtect, validate_csrf
from wtforms.validators import ValidationError


class SMTPConnection(Connection):
    def configure_host(self):
        options = self.mail
        timeout = current_app.config['MAIL_TIMEOUT']
        if options.use_ssl and options.use_tls:
            raise ValueError('Выберите один режим SMTP')
        if not (options.use_ssl or options.use_tls) and options.server not in ('localhost', '127.0.0.1', '::1'):
            raise ValueError('Для удалённого SMTP нужен защищённый канал')
        if options.use_ssl:
            host = smtplib.SMTP_SSL(options.server, options.port, timeout=timeout,
                                    context=ssl.create_default_context())
        else:
            host = smtplib.SMTP(options.server, options.port, timeout=timeout)
        try:
            if options.use_tls:
                host.starttls(context=ssl.create_default_context())
            if options.username:
                if not options.password:
                    raise ValueError('Не настроен пароль SMTP')
                host.login(options.username, options.password)
        except Exception:
            host.close()
            raise
        return host


class SiteMail(Mail):
    def connect(self):
        return SMTPConnection(current_app.extensions['mail'])


mail = SiteMail()


def _origin(value, *, origin_header=False):
    """Normalize only the scheme, host and effective port; never log a URL
    which may contain a reset or questionnaire bearer. Reject malformed headers."""
    if not isinstance(value, str) or not value or len(value) > 4096 or any(c.isspace() for c in value):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
                parsed.username is not None or parsed.password is not None):
            return None
        if origin_header and (parsed.path or parsed.query or parsed.fragment):
            return None
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)
        return parsed.scheme, parsed.hostname.lower(), port
    except (ValueError, UnicodeError):
        return None


def _secret_form_origin_allowed():
    """A bearer-link page intentionally sends no Referer (it contains a secret).
    The synchronizer token is still mandatory. Reject explicit foreign origins
    and cross-site browser navigation; use PUBLIC_BASE_URL as the trusted
    external origin when a reverse proxy presents an internal host to Flask.
    Never trust arbitrary X-Forwarded-Host/Proto headers."""
    fetch_site = request.headers.get('Sec-Fetch-Site', '').lower()
    if fetch_site in ('cross-site', 'same-site'):
        return False
    allowed = {_origin(request.host_url), _origin(current_app.config.get('PUBLIC_BASE_URL'))}
    allowed.discard(None)
    origin = request.headers.get('Origin')
    if origin and origin != 'null' and _origin(origin, origin_header=True) not in allowed:
        return False
    referer = request.headers.get('Referer')
    if referer and _origin(referer) not in allowed:
        return False
    # Privacy settings and no-referrer may suppress both headers. The signed
    # CSRF token is still bound to the browser's session and checked above.
    # An explicitly same-site but different-origin request is not accepted.
    return True


class FamilyCSRFProtect(CSRFProtect):
    def protect(self, *args, **kwargs):
        # All other routes keep Flask-WTF's ordinary strict HTTPS validation.
        # Only the two public bearer-link POST endpoints intentionally hide
        # Referer to avoid leaking the single-use token in the URL. Both still
        # validate the signed, session-bound, time-limited synchronizer token
        # and reject explicit foreign origins. Authenticated questionnaire
        # administration and all other forms keep strict HTTPS validation.
        if request.endpoint not in ('accounts.reset', 'forms.answer') or request.method != 'POST':
            return super().protect(*args, **kwargs)
        field = current_app.config['WTF_CSRF_FIELD_NAME']
        token = request.form.get(field)
        if not token:
            for header in current_app.config['WTF_CSRF_HEADERS']:
                token = request.headers.get(header)
                if token:
                    break
        try:
            validate_csrf(token)
        except ValidationError as exc:
            raise CSRFError(str(exc)) from exc
        if not _secret_form_origin_allowed():
            raise CSRFError('Bearer form origin mismatch.')
        g.csrf_valid = True


csrf = FamilyCSRFProtect()
