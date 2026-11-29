"""Trainable sequence encoder for public speech and current player-visible facts."""
from __future__ import annotations

import hashlib
import re

import numpy as np
import torch
from torch import nn

from full_train.observations import encode_view
from .policy_encoder import PolicyEncoder


_WORDS = re.compile(r"[\u3400-\u9fff]|[a-z]+|\d+")


class SpeechGRU(PolicyEncoder):
    name = "speech-gru"
    version = "1"

    def __init__(self, context, dim, vocab_size, max_speeches, max_tokens):
        super().__init__(dim)
        self.context = context
        self.vocab_size = vocab_size
        self.max_speeches = max_speeches
        self.max_tokens = max_tokens
        self.tokens = nn.Embedding(vocab_size, dim, padding_idx=0)
        self.speakers = nn.Embedding(context.num_players + 1, dim, padding_idx=0)
        self.sequence = nn.GRU(2 * dim + 1, dim, batch_first=True)
        self.fusion = nn.Sequential(nn.Linear(context.baseline_size + dim, dim), nn.Tanh())

    def schema(self):
        return {**super().schema(), "vocab_size": self.vocab_size,
                "max_speeches": self.max_speeches, "max_tokens": self.max_tokens}

    def _tokens(self, text):
        words = _WORDS.findall(text.casefold())[:self.max_tokens]
        features = []
        for index, word in enumerate(words):
            features.append(word)
            if index + 1 < len(words):
                features.append(f"{word}:{words[index + 1]}")
        return [1 + int.from_bytes(hashlib.blake2s(token.encode(), digest_size=4).digest(), "little")
                % (self.vocab_size - 1) for token in features[:self.max_tokens]]

    def prepare(self, observation):
        if observation.num_players != self.context.num_players:
            raise ValueError("speech-gru player count changed")
        current_round = observation.view["round"]
        events = [(observation.player + 1, 0.0, [])]
        for speech in observation.public_speeches[-self.max_speeches:]:
            age = min(1.0, (current_round - speech["round"]) / 14.0)
            events.append((speech["seat"] + 1, age, self._tokens(speech["text"])))
        facts = encode_view(observation.view, [], observation.num_players, self.context.role_names)
        return {"events": events, "facts": facts}

    def collate(self, samples):
        lengths = torch.tensor([len(sample["events"]) for sample in samples])
        width = max(len(sample["events"]) for sample in samples)
        speakers = torch.zeros((len(samples), width), dtype=torch.long)
        ages = torch.zeros((len(samples), width, 1))
        tokens = torch.zeros((len(samples), width, self.max_tokens), dtype=torch.long)
        for row, sample in enumerate(samples):
            for col, (speaker, age, ids) in enumerate(sample["events"]):
                speakers[row, col] = speaker
                ages[row, col, 0] = age
                tokens[row, col, :len(ids)] = torch.as_tensor(ids, dtype=torch.long)
        return {"speakers": speakers, "age": ages, "tokens": tokens, "lengths": lengths,
                "facts": torch.as_tensor(np.stack([sample["facts"] for sample in samples]))}

    def forward(self, batch):
        ids = batch["tokens"]
        count = (ids != 0).sum(-1, keepdim=True).clamp_min(1)
        speech = self.tokens(ids).sum(-2) / count
        events = torch.cat((self.speakers(batch["speakers"]), speech, batch["age"]), dim=-1)
        sequence, _ = self.sequence(events)
        rows = torch.arange(sequence.shape[0], device=sequence.device)
        last = sequence[rows, batch["lengths"] - 1]
        return self.fusion(torch.cat((batch["facts"], last), dim=-1))


def build_speech_gru(context, config):
    values = {"dim": 48, "vocab_size": 1024, "max_speeches": 32, "max_tokens": 48}
    unknown = set(config) - values.keys()
    if unknown:
        raise ValueError(f"unknown speech-gru config: {sorted(unknown)}")
    values.update(config)
    if any(type(value) is not int or value <= 0 for value in values.values()) or values["vocab_size"] < 2:
        raise ValueError("speech-gru sizes must be positive integers and vocab_size must be at least 2")
    return SpeechGRU(context, **values)
