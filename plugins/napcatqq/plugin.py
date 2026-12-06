"""SDK-only hooks. host.py is the separately launched input adapter."""
from dataclasses import replace
from core.contracts import TurnDecision


def register(ctx):
    pending = {}

    @ctx.hook('ingress', 'observe', phase='post', priority=100)
    async def remember(raw, frame):
        if raw.channel == 'napcatqq':
            if len(pending) >= 2048:
                pending.pop(next(iter(pending)))
            pending[frame.turn_id] = bool(raw.raw_meta.get('napcat_wake'))

    @ctx.hook('trigger', 'transform', phase='post', priority=100)
    async def wake(decision, frame):
        explicit = pending.pop(frame.turn_id, False)
        if explicit and decision.action != 'silent':
            return TurnDecision('respond', 'napcat.explicit', 1, 'mention')
        return decision
