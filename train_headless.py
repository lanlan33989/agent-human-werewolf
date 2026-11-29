"""Root-level CLI for the OpenSpiel headless engine (no web server/audio required)."""
from __future__ import annotations
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent / "backend"


def main():
    sys.path.insert(0, str(BACKEND))
    commands = {
        "train": "werewolf_spiel.train_ppo",
        "smoke": "werewolf_spiel.smoke",
        "evaluate": "werewolf_spiel.arena",
        "league": "role_league.cli",
        "gate": "werewolf_spiel.production_gate",
    }
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print("Usage: python train_headless.py {train,smoke,evaluate,gate,league} [options]")
        print("Add --help after a command for options.")
        return
    name = sys.argv.pop(1)
    if name not in commands:
        raise SystemExit(f"Unknown command {name!r}; choose {', '.join(commands)}")
    import importlib
    importlib.import_module(commands[name]).main()


if __name__ == "__main__":
    main()
