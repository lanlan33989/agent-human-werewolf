"""Trainable or frozen pluggable policy input encoders.

prepare: once at rollout, can tokenize/call a frozen external model.
collate: pack stored payloads; supports sequences/graphs/multiple modalities.
forward: deterministic differentiable projection into [batch, output_dim].
"""
from __future__ import annotations
import copy
import importlib
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np
import torch
from torch import nn
from full_train.observations import encode_view
from .heuristic_prior import HeuristicPrior
from .policy_input import PlayerObservation

POLICY_NETWORKS = ("mlp-v1", "residual-v1")

@dataclass(frozen=True)
class EncoderContext:
    num_players: int
    role_names: tuple[str, ...]
    baseline_size: int
    num_actions: int
    role_counts: tuple[int, ...] = ()


def context_for(game) -> EncoderContext:
    roles = tuple(game.codec.claim_roles)
    board_roles = [role.value for role in game.board.roles]
    return EncoderContext(game.num_players(), roles, game.observation_size,
                          game.codec.size, tuple(board_roles.count(role) for role in roles))


class PolicyEncoder(nn.Module):
    """Implement prepare/collate/forward; define unique name/version/output_dim.

    prepare must be non-trainable and must not depend on current model weights.
    Keep trainable token/graph/history processing inside forward. It is called
    both during rollout and PPO; eval mode keeps dropout/BN stable.
    Payloads may be nested dict/list/tuple, strings, scalars, NumPy arrays or
    tensors. Encode graph topology as indices and features rather than objects.
    No untrusted script or State objects in payload. The trainer supports
    CPU and explicit available GPU devices.
    """
    name = "abstract"
    version = "1"

    def __init__(self, output_dim: int):
        super().__init__()
        if not isinstance(output_dim, int) or isinstance(output_dim, bool) or output_dim <= 0:
            raise ValueError("output_dim must be a positive integer")
        self.output_dim = output_dim

    def prepare(self, observation: PlayerObservation) -> Any:
        raise NotImplementedError

    def collate(self, samples: list[Any]) -> Any:
        raise NotImplementedError

    def forward(self, batch: Any) -> torch.Tensor:
        raise NotImplementedError

    def move_batch(self, batch: Any, device: torch.device) -> Any:
        """Override for graph libraries or custom batch objects."""
        return move_tensors(batch, device)

    def metrics(self) -> dict:
        """Optional JSON-serializable diagnostics; not training features."""
        return {}

    def schema(self) -> dict:
        return {"name": self.name, "version": self.version,
                "output_dim": self.output_dim}


def snapshot_payload(x):
    """Store data, not computation graphs, references to Game, or API clients."""
    if isinstance(x, torch.Tensor):
        return x.detach().cpu().clone()
    if isinstance(x, np.ndarray):
        if x.dtype.hasobject:
            raise TypeError("object arrays are not policy payloads")
        return x.copy()
    if isinstance(x, dict):
        if any(not isinstance(k, (str, int)) for k in x):
            raise TypeError("payload dict keys must be strings or integers")
        return {k: snapshot_payload(v) for k, v in x.items()}
    if isinstance(x, list):
        return [snapshot_payload(v) for v in x]
    if isinstance(x, tuple):
        return tuple(snapshot_payload(v) for v in x)
    if x is None or isinstance(x, (str, int, float, bool)):
        return x
    raise TypeError(f"unsupported payload: {type(x).__name__}")


def move_tensors(batch, device):
    if isinstance(batch, torch.Tensor):
        return batch.to(device)
    if isinstance(batch, dict):
        return {k: move_tensors(v, device) for k, v in batch.items()}
    if isinstance(batch, list):
        return [move_tensors(v, device) for v in batch]
    if isinstance(batch, tuple):
        return tuple(move_tensors(v, device) for v in batch)
    return batch


def resolve_device(device="cpu") -> torch.device:
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    device = torch.device(device)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA requested but PyTorch cannot access a CUDA device")
    return device


class BaselineEncoder(PolicyEncoder):
    """Keep V3 encoding unchanged: this is a compatibility adapter, not new semantics."""
    name = "v3_baseline"
    version = "1"

    def __init__(self, context: EncoderContext):
        super().__init__(context.baseline_size)
        self.context = context

    def prepare(self, observation):
        return encode_view(observation.view, list(observation.public_speeches),
                           self.context.num_players, self.context.role_names)

    def collate(self, samples):
        return torch.as_tensor(np.stack(samples), dtype=torch.float32)

    def forward(self, batch):
        return batch


class ResidualBlock(nn.Module):
    def __init__(self, width):
        super().__init__()
        self.update = nn.Sequential(nn.LayerNorm(width), nn.Linear(width, width),
                                    nn.SiLU(), nn.Linear(width, width))

    def forward(self, features):
        return features + self.update(features)


class EncodedActorCritic(nn.Module):
    """The encoder is inside the policy network and in its optimizer/state_dict."""
    def __init__(self, encoder: PolicyEncoder, actions: int, hidden: int = 128, network="mlp-v1"):
        super().__init__()
        if network not in POLICY_NETWORKS:
            raise ValueError(f"unknown policy network: {network}")
        self.encoder = encoder
        self.network = network
        self.policy_prior = HeuristicPrior()
        input_layers = [nn.Linear(encoder.output_dim, hidden), nn.Tanh()]
        if network == "mlp-v1":
            self.body = nn.Sequential(*input_layers, nn.Linear(hidden, hidden), nn.Tanh())
        else:
            self.body = nn.Sequential(*input_layers, ResidualBlock(hidden))
        self.pi = nn.Linear(hidden, actions)
        self.v = nn.Linear(hidden, 1)

    @torch.no_grad()
    def prepare(self, observation):
        return snapshot_payload(self.encoder.prepare(observation))

    def collate(self, samples):
        return self.encoder.move_batch(self.encoder.collate(samples), self.pi.weight.device)

    def forward(self, batch):
        return self._action_value(self.encoder(batch))

    def forward_with_belief(self, batch):
        features, probabilities = self.encoder.encode_with_belief(batch)
        logits, values = self._action_value(features)
        return logits, values, probabilities

    def _action_value(self, z):
        if not isinstance(z, torch.Tensor) or z.ndim != 2 or z.shape[1] != self.encoder.output_dim:
            raise ValueError("encoder.forward must produce [batch, output_dim]")
        if not torch.is_floating_point(z) or not bool(torch.isfinite(z).all()):
            raise ValueError("encoder output must be a finite floating-point tensor")
        x = self.body(z.to(device=self.body[0].weight.device, dtype=self.body[0].weight.dtype))
        return self.pi(x), self.v(x).squeeze(-1)


EncoderFactory = Callable[[EncoderContext, dict], PolicyEncoder]


def resolve_factory(encoder: str | EncoderFactory) -> EncoderFactory:
    if callable(encoder):
        return encoder
    if encoder == "language-v2":
        from .language_adapter import build_language_encoder
        return build_language_encoder
    if encoder == "example-sequence":
        from .encoder_examples import build_sequence
        return build_sequence
    if encoder == "speech-gru":
        from .speech_gru import build_speech_gru
        return build_speech_gru
    if isinstance(encoder, str) and encoder in ("player-attention-v1", "belief-attention-v1", "event-attention-v1"):
        from .player_attention import build_attention

        def factory(context, config):
            return build_attention(context, config, encoder)

        return factory
    if encoder == "baseline":
        def factory(context, config):
            if config:
                raise ValueError("baseline accepts no config")
            return BaselineEncoder(context)
        return factory
    if not isinstance(encoder, str) or ":" not in encoder:
        raise ValueError("unknown Encoder; supply a built-in name or trusted module:factory")
    module, name = encoder.split(":", 1)
    factory = getattr(importlib.import_module(module), name)
    if not callable(factory):
        raise TypeError("encoder factory must be callable")
    return factory


def create_model(factory, context, config, *, hidden=128, device="cpu", network="mlp-v1") -> EncodedActorCritic:
    encoder = factory(context, copy.deepcopy(config))
    if not isinstance(encoder, PolicyEncoder):
        raise TypeError("factory must return PolicyEncoder")
    if not encoder.name or encoder.name == "abstract" or not encoder.version:
        raise ValueError("encoder must define a stable name and version")
    if not isinstance(hidden, int) or hidden <= 0:
        raise ValueError("hidden must be a positive integer")
    return EncodedActorCritic(encoder, context.num_actions, hidden, network).to(resolve_device(device)).eval()
