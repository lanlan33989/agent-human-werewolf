"""Replaceable language contracts. Independent of OpenSpiel, PyTorch, and LLM SDKs.

No promise that arbitrary utterances can be interpreted perfectly. Raw text is
always retained, and versions make retraining after swapping models explicit.
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Any, Mapping, Protocol, Sequence

SCHEMA_VERSION = "werewolf-language-v2"
ACTS = frozenset({
    "accuse", "defend", "deny", "claim_role", "report_information",
    "propose_vote", "commit_vote", "question", "answer", "challenge",
    "retract", "agree", "disagree", "promise", "request", "assert", "other",
})


@dataclass(frozen=True)
class Utterance:
    source_id: str
    speaker: int
    text: str
    round_no: int = 1
    phase: str = "discuss"
    audience: str = "public"  # public | wolf_team | private
    visible_to: tuple[int, ...] = ()  # empty for public broadcast


@dataclass(frozen=True)
class EncodeRequest:
    utterance: Utterance
    num_players: int
    visible_history: tuple[Utterance, ...] = ()
    context: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SemanticEvent:
    source_id: str
    speaker: int
    kind: str
    targets: tuple[int, ...] = ()
    quote: str = ""
    confidence: float = 0.5  # extraction confidence, NOT belief of truth
    polarity: str = "affirm"  # affirm | negate | uncertain
    modality: str = "statement"  # statement | question | hypothetical | promise
    time_scope: str = "current"  # current | past | future | unspecified
    condition: str = ""
    evidence_ids: tuple[str, ...] = ()
    value: str = ""
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @property
    def target(self) -> int | None:
        return self.targets[0] if len(self.targets) == 1 else None


@dataclass(frozen=True)
class LanguageEncoding:
    source_id: str
    raw_text: str
    speaker: int
    events: tuple[SemanticEvent, ...]
    embedding: tuple[float, ...]
    embedding_kind: str
    encoder_version: str
    status: str  # ok | fallback
    warnings: tuple[str, ...] = ()
    schema_version: str = SCHEMA_VERSION

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PlannedMove:
    kind: str
    targets: tuple[int, ...] = ()
    role_claim: str | None = None
    evidence_ids: tuple[str, ...] = ()
    condition: str = ""
    content: str = ""  # intent description, not authoritative game fact


@dataclass(frozen=True)
class SpeechPlan:
    moves: tuple[PlannedMove, ...]
    style: str = "neutral"
    audience: str = "public"
    max_chars: int = 280
    language: str = "zh-CN"


@dataclass(frozen=True)
class DecodeRequest:
    plan: SpeechPlan
    speaker: int
    num_players: int
    public_view: Mapping[str, Any]
    public_evidence: Mapping[str, str] = field(default_factory=dict)
    visible_history: tuple[Utterance, ...] = ()


@dataclass(frozen=True)
class SpeechOutput:
    text: str
    status: str  # unchecked | verified | fallback
    decoder_version: str
    warnings: tuple[str, ...] = ()
    schema_version: str = SCHEMA_VERSION


class Encoder(Protocol):
    def encode(self, request: EncodeRequest) -> LanguageEncoding: ...


class Decoder(Protocol):
    def render(self, request: DecodeRequest) -> SpeechOutput: ...


class ChatBackend(Protocol):
    def __call__(self, messages: Sequence[Mapping[str, str]]) -> Any: ...
