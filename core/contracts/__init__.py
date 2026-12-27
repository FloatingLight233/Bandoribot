"""Immutable, versioned public contracts; no implementation dependencies."""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass, replace
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Literal, Protocol
import hashlib
import json


def freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    return value


def plain(value):
    if is_dataclass(value):
        return {f.name: plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def digest(value):
    return hashlib.sha256(json.dumps(plain(value), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def memory_content_hash(content):
    return hashlib.sha256(content.strip().casefold().encode("utf-8")).hexdigest()


def memory_owner_key(value):
    """Canonical owner key for the four-layer memory model."""
    return json.dumps([
        value.tenant_id, value.layer, value.persona_id,
        value.person_id, value.conversation_key, value.actor_id,
    ], ensure_ascii=False, separators=(',', ':'))


@dataclass(frozen=True, kw_only=True)
class Contract:
    schema_version: int = 1

    def __post_init__(self):
        for f in fields(self):
            object.__setattr__(self, f.name, freeze(getattr(self, f.name)))


class PublicError(ValueError):
    """A validation failure whose message is safe to show to the local operator."""
    def __init__(self, message):
        super().__init__(message)
        self.public_message = message


@dataclass(frozen=True)
class TenantKey(Contract):
    tenant_id: str


@dataclass(frozen=True)
class ConversationKey(Contract):
    tenant_id: str
    channel_id: str
    conversation_type: Literal['group', 'private']
    conversation_id: str
    thread_id: str | None = None

    @property
    def policy_id(self):
        prefix = self.conversation_type + ':'
        conversation_id = self.conversation_id if self.conversation_id.startswith(prefix) else prefix + self.conversation_id
        return self.channel_id + ':' + conversation_id

    @property
    def key(self):
        return json.dumps([self.tenant_id, self.channel_id, self.conversation_type,
                           self.conversation_id, self.thread_id], ensure_ascii=False, separators=(',', ':'))


@dataclass(frozen=True)
class ActorKey(Contract):
    tenant_id: str
    channel_id: str
    platform_user_id: str


@dataclass(frozen=True)
class PersonKey(Contract):
    tenant_id: str
    person_id: str


@dataclass(frozen=True)
class Attachment(Contract):
    type: str
    id: str = ''
    url: str = ''
    summary: str = ''
    mime: str = ''
    size: int = 0


@dataclass(frozen=True)
class RawInput(Contract):
    channel: str
    message_id: str
    conversation_type: Literal['group', 'private']
    conversation_id: str
    user_id: str
    text: str
    attachments: tuple[Attachment, ...] = ()
    reply_to: str | None = None
    received_at: float = 0.0
    raw_meta: Mapping[str, Any] = field(default_factory=dict)
    tenant_id: str = 'default'
    thread_id: str | None = None
    source: Literal['user', 'proactive', 'scheduled'] = 'user'


def conversation_of(raw):
    prefix = raw.conversation_type + ':'
    cid = raw.conversation_id if raw.conversation_id.startswith(prefix) else prefix + raw.conversation_id
    return ConversationKey(raw.tenant_id, raw.channel, raw.conversation_type, cid, raw.thread_id)


def is_self_speaker(user_id, bot_user_id, role='user'):
    """Use message role for persisted replies and bot identity for channel echoes."""
    return role == 'assistant' or bool(bot_user_id and user_id == bot_user_id)


@dataclass(frozen=True)
class Message(Contract):
    id: str
    conversation: ConversationKey
    actor: ActorKey
    text: str
    attachments: tuple[Attachment, ...] = ()
    reply_to: str | None = None
    mentions: tuple[str, ...] = ()
    source: str = 'user'
    modality: Literal['text', 'audio_transcription'] = 'text'
    received_at: float = 0.0
    turn_id: str = ''
    tool_calls: tuple[Mapping[str, Any], ...] = ()
    tool_call_id: str = ''
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConfigSnapshot(Contract):
    version: int
    generation: int
    values: Mapping[str, Any]
    schema_hash: str


@dataclass(frozen=True)
class TurnDecision(Contract):
    action: Literal['respond', 'wait', 'silent']
    reason: str
    score: float = 0.0
    policy_id: str = ''
    budget_hint: int = 0


@dataclass(frozen=True)
class ContextBlock(Contract):
    source: str
    title: str
    text: str
    priority: int = 100
    tokens: int = 0
    audience: str = 'private'
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class BudgetPlan(Contract):
    total: int
    reserved_output: int
    caps: Mapping[str, int]
    degrade_reason: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContextSnapshot(Contract):
    history: tuple[Message, ...]
    blocks: tuple[ContextBlock, ...]
    budget: BudgetPlan
    sources: tuple[str, ...] = ()
    degrade_reason: tuple[str, ...] = ()


@dataclass(frozen=True)
class PromptSection(Contract):
    id: str
    text: str
    priority: int = 100
    budget: int = 0
    locked: bool = False
    source: str = ''


@dataclass(frozen=True)
class PromptPacket(Contract):
    system: str
    messages: tuple[Mapping[str, Any], ...]
    sections: tuple[PromptSection, ...]
    hash: str
    template_id: str = 'nine-sections-v1'
    generation_params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMRequest(Contract):
    model: str
    messages: tuple[Mapping[str, Any], ...]
    tools: tuple[Mapping[str, Any], ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    stream: bool = False
    deadline_ms: int | None = None
    request_id: str = ''


@dataclass(frozen=True)
class LLMResponse(Contract):
    text: str
    tool_calls: tuple[Mapping[str, Any], ...] = ()
    usage: Mapping[str, int] = field(default_factory=dict)
    finish_reason: str = ''
    model: str = ''
    latency_ms: int = 0
    raw_ref: str = ''
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    usage_id: str = ''


@dataclass(frozen=True)
class AcceptedOutput(Contract):
    text: str
    actions: tuple[str, ...] = ()
    emotion: str = ''
    citations: tuple[str, ...] = ()
    outcome: Literal['ok', 'blocked', 'empty', 'error'] = 'ok'
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeliveryPart(Contract):
    text: str
    channel: str
    quote: str | None = None
    delay_ms: int = 0
    attachments: tuple[Attachment, ...] = ()


@dataclass(frozen=True)
class DeliveryPlan(Contract):
    parts: tuple[DeliveryPart, ...]
    channels: tuple[str, ...] = ()
    schedule: str = 'sequential'


@dataclass(frozen=True)
class Receipt(Contract):
    channel: str
    message_id: str
    status: Literal['delivered', 'failed', 'unknown']
    at: float
    error: str = ''


@dataclass(frozen=True)
class CommittedTurn(Contract):
    turn_id: str
    accepted: AcceptedOutput | None
    receipts: tuple[Receipt, ...]
    outcome: str
    memory_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class TurnResult(Contract):
    turn_id: str
    outcome: str
    committed: CommittedTurn | None = None
    trace_id: str = ''
    error: str = ''


@dataclass(frozen=True)
class Frame(Contract):
    trace_id: str
    turn_id: str
    stage: str
    plugin_id: str = ''
    contract_version: int = 1
    deadline_ms: int | None = None
    persona_id: str = ''
    persona_name: str = ''


@dataclass(frozen=True)
class StageSpec:
    name: str
    input_type: type
    output_type: type
    replaceable: bool
    invariants: tuple[str, ...]
    default: Callable[..., Awaitable[Any]]


PERSONA_UNIT_TYPES = ('baseline', 'resident', 'trait', 'speech', 'value', 'boundary',
                      'state', 'event', 'relationship', 'world', 'example')


@dataclass(frozen=True)
class PersonaUnit(Contract):
    """One addressable persona unit (structured unit, not a markdown chunk).

    `scope` limits the unit to a scene/state (``global`` means always applicable).
    `known_by` is the knowledge boundary: the unit is renderable only when the
    target audience (the model) is listed. `valid_from`/`valid_to` are epoch
    seconds and 0 means "unbounded"; an expired state must never be rendered as
    current fact. Superseded units stay for audit but are not rendered.
    `label` is an operator-facing mnemonic, never rendered into the prompt.
    """
    id: str
    type: Literal['baseline', 'resident', 'trait', 'speech', 'value', 'boundary',
                  'state', 'event', 'relationship', 'world', 'example']
    text: str
    label: str = ''
    scope: str = 'global'
    known_by: tuple[str, ...] = ('model',)
    status: Literal['active', 'revoked', 'superseded'] = 'active'
    priority: int = 0
    source: str = ''
    evidence: tuple[str, ...] = ()
    valid_from: float = 0.0
    valid_to: float = 0.0
    supersedes: str = ''
    version: int = 1
    loading: Literal['default','always','match','condition'] = 'default'


@dataclass(frozen=True)
class PersonaRender(Contract):
    """Frozen render of one persona for one turn. Values only, no live registry."""
    persona_id: str
    name: str
    version: str
    mode: Literal['legacy', 'unitized', 'compact', 'lora']
    text: str
    unit_ids: tuple[str, ...] = ()
    filtered: tuple[tuple[str, str], ...] = ()
    truncated: tuple[str, ...] = ()
    scene: str = ''
    render_hash: str = ''


@dataclass(frozen=True)
class PersonaText(Contract):
    id: str
    name: str
    version: str
    text: str
    aliases: tuple[str, ...] = ()
    trigger_names: tuple[str, ...] = ()
    persona_mode: Literal['legacy', 'unitized', 'compact', 'lora'] = 'legacy'
    units: tuple[PersonaUnit, ...] = ()


@dataclass(frozen=True)
class SubjectSnapshot(Contract):
    """Frozen per-turn chat-subject profile. Empty values mean "no profile"."""
    subject_id: str = ''
    subject_hash: str = ''
    text: str = ''
    version: int = 0
    truncated: bool = False


@dataclass(frozen=True)
class PersonaBinding(Contract):
    scope: str
    scope_key: str
    persona_id: str
    version: str


@dataclass(frozen=True)
class MemoryItem(Contract):
    id: str
    tenant_id: str
    layer: Literal['world', 'user', 'session']
    persona_id: str = ''
    person_id: str = ''
    conversation_key: str = ''
    actor_id: str = ''
    audience: str = 'shareable'
    kind: str = 'note'
    content: str = ''
    source: str = 'admin'
    confidence: float = 1.0
    created_at: float = 0.0
    origin_conversation: str = ''
    supersedes: str | None = None
    evidence: tuple[str, ...] = ()
    pinned: bool = False
    importance: float = 0.5
    source_conversation_key: str = ''
    importance_source: Literal['default', 'admin', 'extractor', 'migration'] = 'default'
    recalled_at: float = 0.0
    recall_count: int = 0
    decay_class: str = ''
    migration_defaulted: bool = False
    last_confirmed_at: float = 0.0


@dataclass(frozen=True)
class MemoryDraft(Contract):
    kind: str
    content: str
    confidence: float = 0.9
    pinned: bool = False


@dataclass(frozen=True)
class MemoryImportItem(Contract):
    layer: Literal['world', 'user', 'session']
    persona_id: str = ''
    person_id: str = ''
    conversation_key: str = ''
    actor_id: str = ''
    origin_conversation: str = ''
    audience: str = 'shareable'
    kind: str = 'note'
    content: str = ''
    confidence: float = 1.0
    pinned: bool = False
    supersedes: str | None = None
    importance: float = 0.5
    importance_source: Literal['default', 'admin', 'extractor', 'migration'] = 'admin'


@dataclass(frozen=True)
class MemoryImportDocument(Contract):
    items: tuple[MemoryImportItem, ...] = ()


@dataclass(frozen=True)
class MemoryView(Contract):
    item: MemoryItem
    persona_name: str = ''
    actor_label: str = ''
    conversation_title: str = ''
    conversation_type: str = ''
    conversation_missing: bool = False
    origin_conversation_title: str = ''


@dataclass(frozen=True)
class ToolSpec(Contract):
    name: str
    description: str
    parameters: Mapping[str, Any]
    level: Literal['user', 'admin'] = 'admin'
    timeout: float = 60
    result_limit: int = 8000
    read_only: bool = False


@dataclass(frozen=True)
class ToolCall(Contract):
    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ToolResult(Contract):
    call_id: str
    content: str
    outcome: str = 'ok'


@dataclass(frozen=True)
class RelationState(Contract):
    affection: int = 0
    trust: int = 0
    familiarity: int = 0
    mood: str = ''
    mood_intensity: int = 0


@dataclass(frozen=True)
class EmotionSignal(Contract):
    emotion: str
    intensity: int
    motion_tags: tuple[str, ...] = ()
    expression_tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompressionResult(Contract):
    summary: str
    compressed_rounds: int
    kept_rounds: int
    source_range: tuple[str, ...]


@dataclass(frozen=True)
class InitiativeDecision(Contract):
    action: Literal['observe', 'wait', 'send']
    reason: str = ''
    wait_seconds: int = 300


@dataclass(frozen=True)
class TrustedInvocation:
    """Created by an adapter, never deserialized from message metadata."""
    source: str = 'user'
    approval_mode: str = 'deny'
    expected_activity: float | None = None
    task_id: str = ''
    occurrence_id: str = ''
    action_id: str = ''
    fixed_text: str | None = None
    output_attachments: tuple[Attachment, ...] = ()
    current: Any = None


@dataclass(frozen=True)
class BackgroundTask(Contract):
    id: str
    kind: str
    state: str
    attempts: int = 0
    error: str = ''


@dataclass(frozen=True)
class MemoryQuery(Contract):
    tenant_id: str
    layer: str
    persona_id: str = ''
    person_id: str = ''
    conversation_key: str = ''
    actor_id: str = ''
    text: str = ''
    kinds: tuple[str, ...] = ()
    limit: int = 8


@dataclass(frozen=True)
class MemoryHit(Contract):
    item: MemoryItem
    score: float
    why: str = ''
    components: Mapping[str, float] = field(default_factory=dict)


class MemoryStore(Protocol):
    async def query(self, q: MemoryQuery) -> list[MemoryHit]: ...
    async def upsert(self, item: MemoryItem) -> None: ...
    async def delete(self, item_id: str) -> None: ...
    async def export(self) -> bytes: ...
    async def import_(self, data: bytes) -> None: ...


class CommitPort(Protocol):
    async def commit(self, ctx, accepted: AcceptedOutput | None,
                     receipts: tuple[Receipt, ...]) -> CommittedTurn: ...
    def commit_job(self, job_id: str, effects: list[Mapping[str, Any]], *, trace: tuple = ()) -> bool: ...


class LLMProvider(Protocol):
    async def generate(self, request: LLMRequest) -> LLMResponse: ...
