"""Single-writer immutable role-version registry for one board/ruleset.

The registry is deliberately independent of the web service. Each version
contains a method, encoder/decoder metadata and (if neural) a hashed V4
checkpoint. Only promotion changes the champion pointer.
"""
from __future__ import annotations
import copy
import hashlib
import importlib
import inspect
import json
from pathlib import Path
import shutil

from full_train.speech import DECODERS, decoder_supported
from werewolf_spiel.checkpoint import (
    atomic_json, game_signature, game_from_checkpoint, read_checkpoint,
    stable_json,
)
from werewolf_spiel.game import make_game
from werewolf_spiel.heuristic_prior import HeuristicPrior

FORMAT = "werewolf-role-league-v1"
RULE_FILES = ("engine.py", "night_script.py", "full_train/env.py",
              "full_train/actions.py", "werewolf_spiel/game.py")


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def rule_fingerprint():
    backend = Path(__file__).resolve().parents[1]
    return {p: digest(backend / p) for p in RULE_FILES}


def local_factory(path):
    if not isinstance(path, str) or len(path.split(":")) != 2:
        raise ValueError("trusted local factory must be module:function")
    module, name = path.split(":", 1)
    fn = getattr(importlib.import_module(module), name)
    if not callable(fn):
        raise TypeError("factory must be callable")
    source = inspect.getsourcefile(fn)
    if not source:
        raise ValueError("factory must have a versionable Python source file")
    return fn, digest(source)


def check_decoder(decoder):
    if not decoder_supported(decoder):
        raise ValueError("unknown deterministic decoder")
    return None if decoder in DECODERS else local_factory(decoder)[1]


def check_encoder(encoder, config):
    # Built-in league mode is local-only. Custom module factories must be
    # trusted, offline and obey PolicyEncoder's visibility contract.
    if not isinstance(config, dict):
        raise ValueError("encoder_config must be a JSON object")
    if (config.get("backend") == "original-llm" or
            encoder == "language-v2" and config.get("backend", "rule") != "rule"):
        raise ValueError("league forbids the external LLM encoder backend")
    if not isinstance(encoder, str) or encoder == "python-callable":
        raise ValueError("league requires a persisted, importable encoder factory")


class EngineRegistry:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / "league.json"
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        if self.data.get("format") != FORMAT:
            raise ValueError("unsupported league format")
        if self.data["rule_source"] != rule_fingerprint():
            raise ValueError("rule/adapter sources changed; revalidate in a new league")
        self.game = game_from_checkpoint({"game_signature": self.data["game_signature"]})

    @classmethod
    def initialize(cls, root, players=6, *, max_rounds=14, max_actions=1500):
        root = Path(root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        if (root / "league.json").exists():
            raise FileExistsError("league already exists")
        game = make_game(players, max_rounds=max_rounds, max_actions=max_actions)
        roles = sorted({r.value for r in game.board.roles})
        data = {"format": FORMAT, "game_signature": game_signature(game),
                "rule_source": rule_fingerprint(), "versions": {}, "champions": {},
                "releases": []}
        for r in roles:
            name = f"{r}:v1"
            data["versions"][name] = {"id": name, "role": r, "version": 1,
                "parent": None, "kind": "rule", "decoder": "inline-v1",
                "encoder": None, "encoder_config": {}, "checkpoint": None,
                "checkpoint_sha256": None, "training": None}
            data["champions"][r] = name
        data["releases"].append({"generation": 0, "champions": copy.deepcopy(data["champions"]),
                                 "evaluation": None})
        atomic_json(root / "league.json", data)
        return cls(root)

    @property
    def roles(self):
        return tuple(sorted(self.data["champions"]))

    def get(self, version):
        try:
            return copy.deepcopy(self.data["versions"][version])
        except KeyError:
            raise ValueError(f"unknown engine version {version}") from None

    def champion(self, role):
        if role not in self.roles:
            raise ValueError(f"role {role!r} is absent on this board")
        return self.data["champions"][role]

    def snapshot(self, exclude=()):
        exclude = set(exclude)
        return {"champions": copy.deepcopy(self.data["champions"]),
                "history": {r: sorted([v["id"] for v in self.data["versions"].values()
                                       if v["role"] == r and v["id"] not in exclude
                                       and v["id"] != self.champion(r)])
                            for r in self.roles}}

    def checkpoint_path(self, spec):
        rel = spec["checkpoint"]
        if rel is None:
            raise ValueError("engine has no neural checkpoint")
        path = (self.root / rel).resolve()
        if not path.is_relative_to(self.root) or digest(path) != spec["checkpoint_sha256"]:
            raise ValueError("checkpoint is outside registry or its checksum changed")
        return path

    def _commit(self):
        atomic_json(self.path, self.data)

    def register(self, role, *, kind, decoder="inline-v1", checkpoint=None,
                 training=None, parent=None, factory=None, engine_config=None, prior_strength=None):
        champion = self.champion(role)
        if parent is not None and self.get(parent)["role"] != role:
            raise ValueError("parent must be same role")
        if kind not in {"rule", "random", "ppo", "custom"}:
            raise ValueError("unsupported engine kind")
        if prior_strength is not None and kind != 'ppo':
            raise ValueError('policy prior applies only to neural engines')
        decoder_hash = check_decoder(decoder)
        if kind != "custom" and (factory is not None or engine_config):
            raise ValueError("factory/engine_config apply only to custom engines")
        engine_config = stable_json(engine_config or {})
        if not isinstance(engine_config, dict):
            raise ValueError("engine_config must be a JSON object")
        factory_hash = local_factory(factory)[1] if kind == "custom" else None
        version = 1 + max(v["version"] for v in self.data["versions"].values()
                          if v["role"] == role)
        name = f"{role}:v{version}"
        spec = {"id": name, "role": role, "version": version,
                "parent": parent or champion, "kind": kind, "decoder": decoder,
                "decoder_sha256": decoder_hash, "factory": factory,
                "factory_sha256": factory_hash, "engine_config": engine_config,
                "encoder": None, "encoder_config": {}, "checkpoint": None,
                "checkpoint_sha256": None, "training": stable_json(training)}
        if kind == "ppo":
            if checkpoint is None:
                raise ValueError("PPO must supply a checkpoint")
            meta = read_checkpoint(checkpoint)
            if meta["game_signature"] != self.data["game_signature"]:
                raise ValueError("incompatible game/action checkpoint")
            check_encoder(meta["encoder_factory"], meta["encoder_config"])
            prior = HeuristicPrior.from_metadata(meta.get('policy_prior'))
            if prior_strength is not None:
                prior = HeuristicPrior(prior_strength)
            # A separate immutable file; never share a mutable run checkpoint.
            rel = Path("engines") / role / f"v{version}" / "policy.pt"
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=False)
            shutil.copyfile(checkpoint, dest)
            spec.update(encoder=meta["encoder_factory"],
                        encoder_config=meta["encoder_config"],
                        encoder_schema=meta["encoder_schema"],
                        network=meta.get("network", "mlp-v1"),
                        policy_prior=prior.metadata(),
                        hidden=meta["hidden"], checkpoint=rel.as_posix(),
                        checkpoint_sha256=digest(dest))
        elif checkpoint is not None:
            raise ValueError("non-neural engine cannot use a checkpoint")
        self.data["versions"][name] = spec
        self._commit()
        return name

    def _promote(self, candidate, baseline, snapshot, report_path, *, passed):
        # Internal API: the manager computes the gate from real paired games.
        # No force-promotion CLI. Reject stale baseline/lineup.
        spec = self.get(candidate)
        role = spec["role"]
        if self.champion(role) != baseline or self.data["champions"] != snapshot["champions"]:
            raise ValueError("champion roster changed after evaluation")
        if not passed or candidate == baseline:
            raise ValueError("candidate did not pass promotion gate")
        self.data["champions"][role] = candidate
        self.data["releases"].append({"generation": len(self.data["releases"]),
            "champions": copy.deepcopy(self.data["champions"]),
            "evaluation": str(Path(report_path).relative_to(self.root))})
        self._commit()
