"""Shared conservative text estimate. Actual provider usage remains authoritative."""
import json
import math
import re
from core.contracts import plain


def estimate(text):
    text = str(text or '')
    cjk = len(re.findall(r'[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]', text))
    return math.ceil(cjk * 1.5 + (len(text) - cjk) / 3)


def messages_cost(messages):
    return 3 + sum(4 + estimate(json.dumps(plain(m), ensure_ascii=False)) for m in messages)
