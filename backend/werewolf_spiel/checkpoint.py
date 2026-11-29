"""Versioned checkpoint and rule/action/encoder schema checks."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import os
import torch
from full_train.env import HEADLESS_PROTOCOL

from .game import make_game
from .heuristic_prior import HeuristicPrior
from .policy_encoder import context_for, create_model, resolve_device, resolve_factory

FORMAT = "werewolf-headless-policy-v2"


def game_signature(game):
    from engine import Rules
    rules = game.rules if game.rules is not None else Rules()
    return {
        "headless_protocol": HEADLESS_PROTOCOL,
        "players": game.num_players(),
        "max_rounds": game.max_rounds,
        "max_actions": game.max_actions,
        "board": {"key": game.board.key, "roles": sorted(r.value for r in game.board.roles),
                  "lives": game.board.lives},
        "rules": asdict(rules),
        "roles": list(game.codec.claim_roles),
        "actions": [[c.kind, c.target] for c in game.codec.id_to_command],
        "custom_stages": sorted(game.stage_handlers),
    }


def factory_id(encoder):
    if isinstance(encoder, str):
        return encoder
    module = getattr(encoder, "__module__", None)
    name = getattr(encoder, "__qualname__", None)
    if module and name and "<" not in name and "." not in name:
        return f"{module}:{name}"
    # A non-importable closure/callable is still usable in Python; restoring
    # it requires explicitly supplying the trusted factory.
    return "python-callable"


def stable_json(obj):
    return json.loads(json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True))


def metadata(game, model, encoder, config, hidden, iteration):
    return {
        "format": FORMAT,
        "players": game.num_players(),
        "obs_size": model.encoder.output_dim,
        "num_actions": game.codec.size,
        "iterations": iteration,
        "game_signature": game_signature(game),
        "encoder_factory": factory_id(encoder),
        "encoder_config": stable_json(config),
        "encoder_schema": stable_json(model.encoder.schema()),
        "network": model.network,
        "policy_prior": model.policy_prior.metadata(),
        "hidden": hidden,
    }


def atomic_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def save_policy(path, game, model, encoder, config, hidden, iteration):
    meta = metadata(game, model, encoder, config, hidden, iteration)
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    torch.save({**meta, "state_dict": model.state_dict()}, tmp)
    os.replace(tmp, path)
    return meta


def read_checkpoint(path):
    # Do not load pickle-defined arbitrary classes; import a trusted encoder
    # factory only when constructing the model.
    checkpoint = torch.load(Path(path), map_location="cpu", weights_only=True)
    if not isinstance(checkpoint, dict) or checkpoint.get("format") != FORMAT:
        raise ValueError("not a V4 policy checkpoint; create a fresh compatible policy")
    return checkpoint


def game_from_checkpoint(checkpoint):
    from engine import Rules
    signature = checkpoint["game_signature"]
    if signature.get("headless_protocol") != HEADLESS_PROTOCOL:
        raise ValueError("checkpoint or league uses a different Headless protocol; create a new run")
    if signature["custom_stages"]:
        raise ValueError("custom-stage checkpoint requires caller-supplied game")
    game = make_game(signature["players"], max_rounds=signature["max_rounds"],
                     max_actions=signature["max_actions"], rules=Rules(**signature["rules"]))
    if game_signature(game) != signature:
        raise ValueError("board/action schema differs; supply matching game from Python")
    return game


def restore_policy(checkpoint, *, game=None, device="cpu", encoder=None):
    """Restore a policy for evaluation. Only use trusted factory names/checkpoints."""
    if game is None:
        game = game_from_checkpoint(checkpoint)
    if game_signature(game) != checkpoint["game_signature"]:
        raise ValueError("checkpoint game/action/rules schema mismatch")
    if encoder is None and checkpoint["encoder_factory"] == "python-callable":
        raise ValueError("checkpoint requires caller-supplied encoder factory")
    factory = resolve_factory(checkpoint["encoder_factory"] if encoder is None else encoder)
    model = create_model(factory, context_for(game), checkpoint["encoder_config"],
                         hidden=checkpoint["hidden"], device=resolve_device(device),
                         network=checkpoint.get("network", "mlp-v1"))
    if stable_json(model.encoder.schema()) != checkpoint["encoder_schema"]:
        raise ValueError("checkpoint encoder schema mismatch; retrain after changing Encoder")
    if (model.encoder.output_dim != checkpoint["obs_size"] or
            model.pi.out_features != checkpoint["num_actions"]):
        raise ValueError("checkpoint network dimensions mismatch")
    model.load_state_dict(checkpoint["state_dict"], strict=True)
    model.policy_prior = HeuristicPrior.from_metadata(checkpoint.get('policy_prior'))
    return game, model.eval()


def load_policy(path, **kwargs):
    checkpoint = read_checkpoint(path)
    game, model = restore_policy(checkpoint, **kwargs)
    return game, model, checkpoint
