import os
import re
import json
import logging
import sys
from core.contracts import digest

from contextlib import contextmanager
from contextvars import ContextVar

_secrets = set()
_active_core = ContextVar('bandori_core_name', default='管理服务')


@contextmanager
def core_context(name):
    token = _active_core.set(name)
    try:
        yield
    finally:
        _active_core.reset(token)


def register_secrets(values):
    # Retain rotated keys for in-flight calls until process exit.
    _secrets.update(value for value in values if isinstance(value, str) and value)


def redact(text):
    text = str(text)
    for value in sorted(_secrets, key=len, reverse=True):
        text = text.replace(value, '[REDACTED]')
    for key, value in os.environ.items():
        if any(word in key.upper() for word in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD')) and len(value) >= 6:
            text = text.replace(value, '[REDACTED]')
    text = re.sub(r'(?i)(bearer\s+|sk-)[\w.\-]+', '[REDACTED]', text)
    return text


class SecretFormatter(logging.Formatter):
    def format(self, record):
        record.core_name = _active_core.get()
        return redact(super().format(record))


def configure_logging(level='INFO'):
    root = logging.getLogger()
    if not any(getattr(h, '_bandoribot', False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler._bandoribot = True
        handler.setFormatter(SecretFormatter('%(asctime)s [%(core_name)s] %(levelname)-7s %(message)s', datefmt='%H:%M:%S'))
        root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)


def event(name, *, level=logging.INFO, **fields):
    # Sanitize before creating LogRecord, so additional handlers cannot leak keys.
    detail = ' '.join(f'{key}={json.dumps(redact(str(value))[:4000], ensure_ascii=False)}' for key, value in fields.items())
    logging.getLogger('bandoribot').log(level, '%s %s', name, detail)


def safe_error(exc):
    # Exception messages from providers/plugins may contain arbitrary user data.
    return type(exc).__name__


def payload_summary(payload):
    return {'type': type(payload).__name__, 'hash': digest(payload)}
