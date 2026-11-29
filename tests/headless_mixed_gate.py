"""Run the default OpenSpiel boards with local scripted, random and rule agents."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys


def run(episodes, seed, boards, start_index, max_rounds, passive_script=False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from full_train.agents import Decision, RandomAgent, RuleAgent
    from werewolf_spiel.game import make_game
    from werewolf_spiel.train_ppo import play

    class ScriptedAgent:
        def __init__(self, seed):
            self.offset = seed

        def decide(self, observation):
            commands = observation.legal_commands
            round_number = observation.view['round']
            if not passive_script:
                allies = {observation.player, *observation.view.get('team_mates', ())}
                kills = [action for action, kind, target in commands
                         if kind == 'kill' and target >= 0 and target not in allies]
                if kills and round_number % 2:
                    return Decision(kills[(self.offset + round_number) % len(kills)]), None
                votes = [action for action, kind, target in commands
                         if kind == 'vote' and target >= 0 and target != observation.player]
                if votes:
                    stage = (observation.view.get('runoff') or {}).get('stage', 0)
                    return Decision(votes[(self.offset + round_number + stage) % len(votes)]), None
            for action, kind, target in commands:
                if kind in ("pass", "say_pass", "confirm") or (
                    kind in ("kill", "guard", "shoot") and target == -1
                ):
                    return Decision(action), None
            return Decision(commands[self.offset % len(commands)][0]), None

    result = {}
    factories = (ScriptedAgent, RandomAgent, RuleAgent)
    for seats in boards:
        game = make_game(seats, max_rounds=max_rounds)
        winners = Counter()
        roles = set()
        failures = []
        for index in range(start_index, start_index + episodes):
            match = seed + seats * 1_000_000 + index
            agents = [
                factories[(seat + index) % 3](match * seats + seat)
                for seat in range(seats)
            ]
            try:
                run_result = play(game, seed=match, agents=agents, collect=False)
                if run_result["truncated"]:
                    failures.append({"seed": match, "index": index, "type": "truncated",
                                     "round": run_result["rounds"],
                                     "decisions": run_result["decision_count"]})
                    continue
                winner = run_result["winner"]
                expected = [1.0 if ("wolf" if role == "wolf" else "good") == winner else -1.0
                            for role in run_result["roles"]]
                if winner not in ("wolf", "good") or run_result["rewards"] != expected:
                    failures.append({"seed": match, "type": "invalid_terminal_result"})
                    continue
                winners[winner] += 1
                roles.update(run_result["roles"])
            except Exception as error:
                failures.append({"seed": match, "type": type(error).__name__, "detail": str(error)})
        result[seats] = {"episodes": episodes, "max_rounds": max_rounds,
                         "first_seed": seed + seats * 1_000_000 + start_index,
                         "scripted_profile": "passive" if passive_script else "alternating",
                         "winners": dict(winners), "roles": sorted(roles),
                         "failures": failures}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--episodes", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261129)
    parser.add_argument("--board", type=int, choices=(6, 9, 12, 15))
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--max-rounds", type=int, default=14)
    parser.add_argument("--passive-script", action="store_true",
                        help="replay the original scripted agent that always skips wolf kills")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.episodes <= 0 or args.start_index < 0 or args.max_rounds <= 0:
        parser.error("episodes and max-rounds must be positive, start-index must be nonnegative")
    boards = (args.board,) if args.board else (6, 9, 12, 15)
    results = run(args.episodes, args.seed, boards, args.start_index, args.max_rounds, args.passive_script)
    payload = json.dumps(results, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    if any(data["failures"] for data in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
