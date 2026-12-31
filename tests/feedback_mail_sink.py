"""Loopback-only SMTP acceptance/rejection fixture, never an outbound client."""
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Lock, Thread


class Handler(StreamRequestHandler):
    def handle(self):
        self.request.settimeout(4)
        sender = None
        recipients = []
        self.wfile.write(b'220 localhost test sink\r\n')
        while True:
            command = self.rfile.readline(65537)
            if not command:
                return
            verb, _, data = command.strip().partition(b' ')
            verb = verb.upper()
            if verb in (b'EHLO', b'HELO'):
                self.wfile.write(b'250 localhost\r\n')
            elif verb == b'MAIL':
                sender = data
                self.wfile.write(b'250 accepted\r\n')
            elif verb == b'RCPT':
                if self.server.reject:
                    self.wfile.write(b'550 synthetic refusal\r\n')
                else:
                    recipients.append(data)
                    self.wfile.write(b'250 accepted\r\n')
            elif verb == b'DATA':
                self.wfile.write(b'354 end with dot\r\n')
                rows = []
                while True:
                    line = self.rfile.readline(65537)
                    if not line:
                        return
                    if line == b'.\r\n':
                        break
                    rows.append(line[1:] if line.startswith(b'..') else line)
                with self.server.messages_lock:
                    self.server.messages.append((sender, recipients[:],
                        BytesParser(policy=policy.default).parsebytes(b''.join(rows))))
                self.wfile.write(b'250 accepted by synthetic sink\r\n')
            elif verb == b'RSET':
                sender, recipients = None, []
                self.wfile.write(b'250 reset\r\n')
            elif verb == b'NOOP':
                self.wfile.write(b'250 ok\r\n')
            elif verb == b'QUIT':
                self.wfile.write(b'221 bye\r\n')
                return
            else:
                self.wfile.write(b'500 unsupported\r\n')


class Sink(ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


@contextmanager
def feedback_sink():
    with Sink(('127.0.0.1', 0), Handler) as server:
        server.reject = False
        server.messages = []
        server.messages_lock = Lock()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)
