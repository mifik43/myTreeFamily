import smtplib
import ssl

from flask import current_app
from flask_mail import Connection, Mail
from flask_wtf.csrf import CSRFProtect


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
csrf = CSRFProtect()
