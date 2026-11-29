"""Bidirectional language adapters. All actual LLM calls are injected, not imported.

IMPORTANT: external model callbacks run *outside* the OpenSpiel search state.
This module does not assign identities or prescribe strategic decisions.
"""
from __future__ import annotations
import hashlib
import json
import math
import re
from typing import Callable, Any
from .protocol import SemanticEvent, SpeechPlan


def hash_embedding(text: str, dim: int = 64) -> list[float]:
    """Reproducible cheap smoke-test vector. NOT a trained semantic embedding."""
    v = [0.] * dim
    tokens = re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9]+|[^\s]", text)
    grams = ["".join(tokens[i:i + 2]) for i in range(max(0, len(tokens) - 1))]
    for token in tokens + grams:
        digest = hashlib.sha256(token.encode("utf8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1. if digest[4] % 2 else -1.
        v[idx] += sign
    norm = math.sqrt(sum(z * z for z in v)) or 1.
    return [z / norm for z in v]


class RuleEncoder:
    """Deterministic fallback. It explicitly does NOT infer wolf probabilities."""
    def encode(self, seat: int, text: str, source_id: str, n_players: int) -> dict:
        events = []
        # A restrictive Chinese toy grammar for baseline and round-trip checks.
        for match in re.finditer(r"(?:不|没有|并非)?(?:怀疑|指控|认为)(\d+)号", text):
            target = int(match.group(1)) - 1
            if 0 <= target < n_players:
                kind = "deny" if match.group(0).startswith(("不", "没有", "并非")) else "accuse"
                events.append(SemanticEvent(seat, kind, target,
                                            match.group(0), source_id, 1.0))
        for match in re.finditer(r"(?:支持|相信|保护)(\d+)号", text):
            target = int(match.group(1)) - 1
            if 0 <= target < n_players:
                events.append(SemanticEvent(seat, "defend", target,
                                            match.group(0), source_id, 1.0))
        return {"events": events, "embedding": hash_embedding(text),
                "raw_text": text, "source_id": source_id}


class StructuredLLMEncoder:
    """LLM must only extract explicitly stated events, not game outcomes.

    chat_fn accepts OpenAI-style [{role, content}] and returns a JSON STRING.
    Adapt existing repo: lambda msgs: LLM.chat_messages(msgs, timeout=30).
    """
    def __init__(self, chat_fn: Callable[[list[dict[str, str]]], str],
                 embedding_fn: Callable[[str], list[float]] | None = None):
        self.chat_fn = chat_fn
        self.embedding_fn = embedding_fn
        self.fallback = RuleEncoder()

    def encode(self, seat: int, text: str, source_id: str, n_players: int) -> dict:
        system = ("你是严格的语言转录结构化器。仅提取发言中明确出现的事件，禁止猜测真实身份、"
                  "猜测欺骗、估计狼人概率或补全未说的事实。输出严格JSON: "
                  '{"events":[{"kind":"accuse|defend|claim_role|deny|other",'
                  '"target":null或从0开始的座位号,"quote":"原文精确片段",'
                  '"confidence":0.0到1.0}]}。'
                  "若含糊或缺信息，events可以为空。quote必须是原文逐字子串。")
        user = json.dumps({"seat": seat, "n_players": n_players, "text": text},
                          ensure_ascii=False)
        try:
            raw = self.chat_fn([{"role": "system", "content": system},
                                {"role": "user", "content": user}])
            payload = json.loads(raw)
            events = []
            for row in payload.get("events", []):
                kind = row.get("kind")
                if kind not in ("accuse", "defend", "claim_role", "deny", "other"):
                    continue
                quote = str(row.get("quote", ""))
                if not quote or quote not in text:
                    continue
                target = row.get("target")
                if target is not None:
                    if not isinstance(target, int) or isinstance(target, bool) or not 0 <= target < n_players:
                        continue
                conf = float(row.get("confidence", 0.5))
                events.append(SemanticEvent(seat, kind, target, quote, source_id,
                                            max(0., min(1., conf))))
            return {"events": events,
                    "embedding": (self.embedding_fn(text) if self.embedding_fn
                                  else hash_embedding(text)),
                    "raw_text": text, "source_id": source_id}
        except (ValueError, TypeError, KeyError, AttributeError):
            return self.fallback.encode(seat, text, source_id, n_players)


class TemplateDecoder:
    """Fast deterministic renderer used during training and LLM outage."""
    def render(self, plan: SpeechPlan, public_view: dict) -> str:
        if plan.intent == "accuse" and plan.target is not None:
            return f"我怀疑{plan.target + 1}号，希望大家核对他的发言。"
        if plan.intent == "defend" and plan.target is not None:
            return f"我支持{plan.target + 1}号目前的观点，但仍需要证据。"
        return "目前信息不足，我暂时不作明确判断。"


class ControlledLLMDecoder:
    """A separate outward roleplaying interface; no LLM inside game-tree nodes.

    Only the player-specific view may be passed. Post-check is a weak semantic
    guard, not a security boundary: use server-side permissions for real games.
    """
    def __init__(self, chat_fn: Callable[[list[dict[str, str]]], str]):
        self.chat_fn = chat_fn
        self.fallback = TemplateDecoder()
        self.checker = RuleEncoder()

    def render(self, plan: SpeechPlan, public_view: dict) -> str:
        safe_view = {k: public_view.get(k) for k in
                     ("seat", "round", "phase", "public_log", "players", "board_fact")}
        system = ("你是狼人杀玩家发言器。必须完成指定战略动作，不增加额外的身份声称、"
                  "验人结果或未提供的事实。只能基于给定合法可见信息说话。"
                  '仅输出JSON: {"text":"简洁自然的一段中文发言"}。')
        user = json.dumps({"plan": {"intent": plan.intent, "target": plan.target,
                                     "style": plan.style, "evidence_ids": list(plan.evidence_ids)},
                           "visible": safe_view}, ensure_ascii=False)
        try:
            answer = self.chat_fn([{"role": "system", "content": system},
                                   {"role": "user", "content": user}])
            out = str(json.loads(answer)["text"]).strip()
            if not out or len(out) > 280:
                raise ValueError("bad length")
            if plan.intent in ("accuse", "defend"):
                evt = self.checker.encode(int(public_view.get("seat", 0)), out,
                                          "generated", len(public_view.get("players", [])))
                if not any(e.kind == plan.intent and e.target == plan.target
                           for e in evt["events"]):
                    raise ValueError("strategy action lost in realization")
            return out
        except (ValueError, TypeError, KeyError, AttributeError):
            return self.fallback.render(plan, public_view)
