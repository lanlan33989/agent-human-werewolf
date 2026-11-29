"""Optional bridge from the existing Language V2 module into PolicyEncoder.

No LLM call occurs in an OpenSpiel transition, clone, or PPO update.
Only public, already-committed speech is sent to this language backend.
This adapter demonstrates reuse; other encoders need not use its projection.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import os

import numpy as np
import torch

from full_train.observations import encode_view
from werewolf_language import (EncodeRequest, FeatureProjector, FeatureSchema,
                                RuleEncoder, StructuredLLMEncoder, Utterance)
from .policy_encoder import PolicyEncoder


class LanguageV2PolicyEncoder(PolicyEncoder):
    name = "language-v2"
    version = "1"

    def __init__(self, context, language_encoder, *, embedding_dim, include_baseline=True,
                 cache_size=4096, failure="raise"):
        if cache_size < 0:
            raise ValueError("cache_size must be nonnegative")
        if failure not in {"raise", "fallback"}:
            raise ValueError("failure must be raise or fallback")
        schema = FeatureSchema(context.num_players, embedding_dim, language_encoder.version)
        super().__init__(schema.size + (context.baseline_size if include_baseline else 0))
        self.context = context
        self.language_encoder = language_encoder
        self.projector = FeatureProjector(schema)
        self.include_baseline = include_baseline
        self.cache_size = cache_size
        self.failure = failure
        self.cache = OrderedDict()
        self.calls = 0
        self.cache_hits = 0
        self.fallbacks = 0

    def schema(self):
        return {**super().schema(), "language_schema": self.projector.schema.fingerprint,
                "language_encoder_version": self.language_encoder.version,
                "include_baseline": self.include_baseline, "failure": self.failure}

    def metrics(self):
        return {"calls": self.calls, "cache_hits": self.cache_hits, "fallbacks": self.fallbacks}

    def prepare(self, observation):
        if observation.num_players != self.context.num_players:
            raise ValueError("language encoder player count changed")
        prefix = hashlib.sha256(str(observation.num_players).encode()).digest()
        history, records = [], []
        for speech in observation.public_speeches:
            # A content-addressed prefix ID distinguishes the same position/text
            # occurring after different histories. No private view enters the key
            # or the external request. Reuse across identical public prefixes is safe.
            payload = json.dumps(speech, sort_keys=True, ensure_ascii=False).encode()
            prefix = hashlib.sha256(prefix + payload).digest()
            source = prefix.hex()
            utterance = Utterance(source, int(speech["seat"]), str(speech["text"]),
                                  round_no=int(speech["round"]), phase="public_speech")
            record = self.cache.get(source)
            if record is not None:
                self.cache_hits += 1
                self.cache.move_to_end(source)
            else:
                self.calls += 1
                record = self.language_encoder.encode(
                    EncodeRequest(utterance, observation.num_players,
                                  tuple(history[-12:]), {}))
                if (record.source_id != source or record.raw_text != utterance.text or
                        record.speaker != utterance.speaker):
                    raise ValueError("language encoder changed source identity")
                if record.status != "ok":
                    self.fallbacks += 1
                    if self.failure == "raise":
                        raise RuntimeError("language encoding failed; explicit fallback not enabled")
                # Built-in adapter uses lexical hash for both modes. Fail closed
                # rather than silently mix different embedding representations.
                if record.embedding_kind != "lexical_hash":
                    raise ValueError("unexpected embedding kind; use custom PolicyEncoder for provider embeddings")
                if (record.encoder_version != self.projector.schema.encoder_version or
                        record.schema_version != self.projector.schema.version or
                        len(record.embedding) != self.projector.schema.embedding_dim or
                        not np.isfinite(record.embedding).all()):
                    raise ValueError("language encoding schema mismatch or nonfinite embedding")
                if self.cache_size:
                    self.cache[source] = record
                    while len(self.cache) > self.cache_size:
                        self.cache.popitem(last=False)
            history.append(utterance)
            records.append(record)
        language = self.projector.transform(records)
        if not self.include_baseline:
            return language
        base = encode_view(observation.view, list(observation.public_speeches),
                           self.context.num_players, self.context.role_names)
        return np.concatenate((base, language)).astype(np.float32)

    def collate(self, samples):
        return torch.as_tensor(np.stack(samples), dtype=torch.float32)

    def forward(self, batch):
        return batch


def build_language_encoder(context, config):
    unknown = set(config) - {"backend", "embedding_dim", "include_baseline",
                             "cache_size", "failure", "model", "temperature"}
    if unknown:
        raise ValueError(f"unknown language-v2 config: {sorted(unknown)}")
    dim = int(config.get("embedding_dim", 32))
    if dim <= 0:
        raise ValueError("embedding_dim must be positive")
    backend = config.get("backend", "rule")
    if backend == "rule":
        language = RuleEncoder(lexical_dim=dim)
    elif backend == "original-llm":
        # Reuse the original project's backend. Credentials come from env only.
        from layers_llm import OpenAICompatLlm
        model = config.get("model") or os.environ.get("LLM_MODEL")
        if not (model and os.environ.get("LLM_BASE_URL") and os.environ.get("LLM_API_KEY")):
            raise ValueError("original-llm requires LLM_BASE_URL, LLM_API_KEY and LLM_MODEL (or config model)")
        temperature = float(config.get("temperature", 0))
        client = OpenAICompatLlm(model=model, temperature=temperature)
        language = StructuredLLMEncoder(client.chat_messages,
                                        model_name=f"{model}:temp={temperature}:lexical={dim}",
                                        lexical_dim=dim)
    else:
        raise ValueError("language-v2 backend must be rule or original-llm")
    return LanguageV2PolicyEncoder(context, language, embedding_dim=dim,
                                   include_baseline=bool(config.get("include_baseline", True)),
                                   cache_size=int(config.get("cache_size", 4096)),
                                   failure=config.get("failure", "raise"))
