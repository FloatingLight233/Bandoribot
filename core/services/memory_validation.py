"""Shared validation for administrator, compose and import memory content."""
import math
from core.observability import redact

KINDS = {'profile', 'preference', 'relationship', 'note', 'manual', 'favorite'}
LAYERS = ('world', 'persona', 'persona_person', 'persona_session')


def validate_fields(kind, content, confidence, pinned):
    if kind not in KINDS:
        raise ValueError('Invalid memory kind')
    if not isinstance(content, str) or not content.strip() or len(content.strip()) > 500:
        raise ValueError('Memory content must contain 1–500 characters')
    if redact(content) != content:
        raise ValueError('Memory contains a known secret')
    if type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ValueError('Invalid confidence')
    if type(pinned) is not bool:
        raise ValueError('Invalid pinned flag')
    return content.strip()
