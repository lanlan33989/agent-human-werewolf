"""Role League Management CLI. All built-in league engines run without LLM."""
from __future__ import annotations
import argparse
import json
from .registry import EngineRegistry
from .manager import evaluate_candidate, iterate, train_candidate
from full_train.speech import DECODERS
from werewolf_spiel.policy_encoder import POLICY_NETWORKS


def train_args(p):
    p.add_argument("--encoder", default="baseline", help="baseline, language-v2, example-sequence, speech-gru, or trusted module:factory")
    p.add_argument("--encoder-config", type=json.loads, default={})
    p.add_argument("--decoder", default="inline-v1", help=f"{', '.join(DECODERS)}, or trusted local module:function")
    p.add_argument("--network", choices=POLICY_NETWORKS, default="mlp-v1")
    p.add_argument("--hidden", type=int, default=128)
    p.add_argument("--iterations", type=int, default=4)
    p.add_argument("--games-per-iter", type=int, default=24)
    p.add_argument("--scope", choices=["single", "all"], default="single")
    p.add_argument("--lr", type=float, default=3e-4)
    p.add_argument("--ppo-epochs", type=int, default=3)
    p.add_argument("--batch-size", type=int, default=256)
    p.add_argument("--device", default="cpu")
    p.add_argument("--warm-start", action="store_true")


def gate_args(p):
    p.add_argument("--pairs", type=int, default=200, help="independent deal pairs per scope")
    p.add_argument("--min-pairs", type=int, default=200)
    p.add_argument("--min-delta", type=float, default=.02)
    p.add_argument("--max-regression", type=float, default=.05)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    def command(name):
        parser = sub.add_parser(name)
        parser.add_argument("--root", required=True, help="one board/rule registry directory")
        return parser

    q = command("init")
    q.add_argument("--players", type=int, choices=[6, 9, 12, 15], default=6)
    q.add_argument("--max-rounds", type=int, default=14)
    q.add_argument("--max-actions", type=int, default=1500)
    command("status")
    q = command("register")
    q.add_argument("--role", required=True)
    q.add_argument("--kind", choices=["rule", "random", "ppo", "custom"], required=True)
    q.add_argument("--decoder", default="inline-v1", help=f"{', '.join(DECODERS)}, or trusted local module:function")
    q.add_argument("--checkpoint")
    q.add_argument("--factory", help="custom local engine factory: module:function")
    q.add_argument("--engine-config", type=json.loads, default={})
    q = command("train")
    q.add_argument("--role", required=True)
    q.add_argument("--seed", type=int, default=42)
    train_args(q)
    q = command("evaluate")
    q.add_argument("--candidate", required=True)
    q.add_argument("--seed", type=int, default=10001)
    q.add_argument("--device", default="cpu")
    q.add_argument("--greedy", action="store_true")
    q.add_argument("--promote", action="store_true")
    gate_args(q)
    q = command("iterate")
    q.add_argument("--roles", nargs="+", default=None, help="omit to train every role")
    q.add_argument("--generations", type=int, default=1)
    q.add_argument("--seed", type=int, default=42)
    q.add_argument("--eval-seed", type=int, default=10001)
    train_args(q)
    gate_args(q)

    kwargs = vars(p.parse_args())
    action, root = kwargs.pop("command"), kwargs.pop("root")
    if action == "init":
        result = EngineRegistry.initialize(root, **kwargs).data
    elif action == "iterate":
        result = iterate(root, **kwargs)
    else:
        registry = EngineRegistry(root)
        if action == "status":
            result = registry.data
        elif action == "register":
            result = {"candidate": registry.register(**kwargs)}
        elif action == "train":
            result = train_candidate(registry, **kwargs)
        else:
            summary = evaluate_candidate(registry, kwargs.pop("candidate"), **kwargs)
            result = {k: v for k, v in summary.items() if k != "games"}
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
