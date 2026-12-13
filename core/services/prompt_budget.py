"""Shared conservative character accounting for prompt messages and tools."""
import json
from core.services.token_estimator import estimate, messages_cost
from core.contracts import plain


def message_cost(messages):
    return messages_cost(messages)


def definition_cost(definition):
    return estimate(json.dumps(plain(definition), ensure_ascii=False))


class PromptBudgetExceeded(ValueError):
    def __init__(self, stage, actual, limit, tool_cost=0):
        self.stage, self.actual, self.limit, self.tool_cost = stage, actual, limit, tool_cost
        super().__init__(f'{stage}: prompt budget {actual} > {limit} (tools {tool_cost})')


def fit_history(messages, limit, tool_cost=0, history_ids=()):
    """Remove oldest whole historical turns; preserve system and current input.

    Recorded turn IDs preserve tool groups and multi-message historical turns.
    For replaced message layouts, user boundaries delimit complete turns.
    """
    messages = list(messages)
    ids = list(history_ids) if len(history_ids) == len(messages)-2 else None
    removed = 0
    while message_cost(messages) + tool_cost > limit and len(messages) > 2:
        if ids:
            first = ids[0]
            count = 1
            while count < len(ids) and ids[count] == first:
                count += 1
            ids = ids[count:]
        else:
            count = 1
            while count < len(messages)-2 and messages[count+1]['role'] != 'user':
                count += 1
        del messages[1:1+count]
        removed += count
    actual = message_cost(messages) + tool_cost
    if actual > limit:
        raise PromptBudgetExceeded('prompt.compile', actual, limit, tool_cost)
    return tuple(messages), removed
