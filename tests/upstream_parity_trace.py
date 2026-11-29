"""Compare pinned upstream Session replays with OpenSpiel.

Run from the project root: python tests/upstream_parity_trace.py --from-git
Use --upstream PATH to compare with a separate clean checkout instead.
The JSON keeps the explicitly accepted seer visibility divergence visible.
"""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

UPSTREAM = "15a8ebb63f80b4270d7f66679da48d3ae9f8f112"
SEED = 17
CASES = ("confirm", "retarget", "timeout", "clear")
FULL_CASES = {f"runoff_to_terminal_{players}": players for players in (6, 9, 12, 15)}
GUARD_CASES = {"guard_default": (True, False), "guard_no_self": (False, False),
               "guard_allow_repeat": (True, True), "guard_no_self_allow_repeat": (False, True)}


def visible_results(views):
    return [view.get("investigations") for view in views]


def scripted_session(players=6):
    import game_api

    # Drive actual open/close callbacks explicitly. Suppress Session's automatic
    # clock polling; only scripted humans act, so there are no model calls.
    class ScriptedSession(game_api.Session):
        def auto_advance(self, *args, **kwargs):
            return "scripted"

    return ScriptedSession(humans=players, ais=0, seed=SEED)


def upstream_trace(case):
    import night_driver
    import night_script

    session = scripted_session()
    game = session.game
    roles = [p.role.value for p in game.players]
    wolves = [p.seat for p in game.players if p.role.is_wolf]
    seer = roles.index("seer")
    target, alternate = wolves[0], roles.index("villager")
    session._nn_nodes = night_script.build(set(roles), game.round)
    session._nn_hard = set()
    trace = {"roles": roles, "seer": seer, "targets": [target, alternate]}
    for index, node in enumerate(session._nn_nodes):
        night_driver._nn_open(session, index)
        stage = node["id"]
        if stage == "wolf":
            for wolf in wolves:
                session.act(wolf, "kill", -1, None)
            for wolf in wolves:
                session.act(wolf, "confirm", None, None)
        elif stage == "seer":
            session.act(seer, "investigate", target, None)
            trace["after_pick"] = visible_results([session.seat_state(s) for s in range(6)])
            if case == "retarget":
                session.act(seer, "investigate", alternate, None)
            if case in ("confirm", "retarget"):
                session.act(seer, "seer_confirm", None, None)
            if case == "clear":
                session.act(seer, "clear", None, None)
        night_driver._nn_close(session, node)
        if stage == "seer_result":
            break
    trace["after_release"] = visible_results([session.seat_state(s) for s in range(6)])
    trace["settlement"] = {key: game.night.get(key) for key in ("kill", "investigate")}
    return trace


def headless_trace(case):
    from engine import Game, make_board
    from full_train.actions import Command
    from werewolf_spiel.game import make_game

    # Reproduce the same pinned native shuffle, then feed the role deal through
    # OpenSpiel's explicit chance interface.
    roles = [p.role.value for p in Game(make_board(0, 6), ["human"] * 6, seed=SEED).players]
    seer, target, alternate = (roles.index(role) for role in ("seer", "wolf", "villager"))
    game = make_game(6)
    state = game.new_initial_state()
    for role in roles:
        state.apply_action(game.role_to_action[role])

    def apply(kind, seat=None):
        state.apply_action(game.codec.encode(Command(kind, seat)))

    def results():
        return visible_results([json.loads(state.observation_string(s)) for s in range(6)])

    for kind, seat in [("kill", -1)] * 2 + [("confirm", None)] * 2 + [("pass", None)] * 2:
        apply(kind, seat)
    assert state.current_player() == seer
    # The historical after_pick field compares upstream's UI selection with
    # the last Headless observation before its atomic submission.
    trace = {"roles": roles, "seer": seer, "targets": [target, alternate], "after_pick": results()}
    final_kind, final_target = {
        "confirm": ("investigate", target), "retarget": ("investigate", alternate),
        "timeout": ("investigate", target), "clear": ("skip", None),
    }[case]
    apply(final_kind, final_target)
    while state.is_chance_node():
        state.apply_action(state.chance_outcomes()[0][0])
    trace["after_release"] = results()
    trace["settlement"] = {key: state._env.g.night.get(key) for key in ("kill", "investigate")}
    return trace


def election_target(game, voter):
    wolves = [p.seat for p in game.alive if p.role.is_wolf]
    if game.round == 1 and game.runoff_stage == 0:
        if len(game.players) % 2 and voter == len(game.players) - 1:
            return -1
        return wolves[voter % 2]
    return wolves[0]


def end_trace(game, decisions):
    return {
        "roles": [p.role.value for p in game.players],
        "public_decisions": decisions,
        "vote_history": game.vote_history,
        "deaths": game.deaths,
        "winner": game.winner,
        "round": game.round,
    }


def upstream_full_trace(players):
    import night_driver
    import night_script

    class FirstOutcome:
        def choice(self, values):
            return values[0]

        def getrandbits(self, bits):
            return 0

    session = scripted_session(players)
    game = session.game
    game.rng = FirstOutcome()
    decisions = []
    for _ in range(500):
        phase = game.phase.value
        if phase == "night":
            session._nn_nodes = night_script.build({p.role.value for p in game.players}, game.round)
            session._nn_hard = set()
            for index, node in enumerate(session._nn_nodes):
                night_driver._nn_open(session, index)
                if node["id"] == "wolf":
                    wolves = [p.seat for p in game.alive if p.role.is_wolf]
                    for seat in wolves:
                        session.act(seat, "kill", -1, None)
                    for seat in wolves if len(wolves) > 1 else ():
                        session.act(seat, "confirm", None, None)
                night_driver._nn_close(session, node)
            game.resolve_night()
        elif phase == "dawn":
            session._advance_dawn()
        elif phase in ("discuss", "lastword"):
            seat = game.current_speaker() if phase == "discuss" else game.current_lastword()
            if seat is None:
                advance = session._advance_discuss if phase == "discuss" else session._advance_lastword
                advance()
            else:
                decisions.append([game.round, phase, game.runoff_stage, seat, None])
                session.act(seat, "speak", None, "（过）")
        elif phase == "vote":
            for seat in game.vote_order:
                if game.can_vote(seat):
                    target = election_target(game, seat)
                    decisions.append([game.round, phase, game.runoff_stage, seat, target])
                    session.act(seat, "vote", target, None)
            session._advance_vote()
        elif phase == "ended":
            trace = end_trace(game, decisions)
            trace["returns"] = [1.0 if ("wolf" if p.role.is_wolf else "good") == game.winner else -1.0
                                for p in game.players]
            return trace
        else:
            raise AssertionError(f"unexpected upstream phase: {phase}")
    raise RuntimeError("upstream scripted game exceeded its decision limit")


def headless_full_trace(players):
    from engine import Game, make_board
    from full_train.actions import Command
    from werewolf_spiel.game import make_game

    roles = [p.role.value for p in Game(make_board(0, players), ["human"] * players, seed=SEED).players]
    game = make_game(players)
    state = game.new_initial_state()
    for role in roles:
        state.apply_action(game.role_to_action[role])
    decisions = []
    night_actions = {"guard": ("guard", -1), "wolf_pick": ("kill", -1), "wolf_finalize": ("confirm", None),
                     "witch_heal": ("pass", None), "witch_poison": ("pass", None),
                     "seer_pick": ("skip", None)}
    for _ in range(500):
        if state.is_terminal():
            assert not state._env.truncated
            trace = end_trace(state._env.g, decisions)
            trace["returns"] = state.returns()
            return trace
        if state.is_chance_node():
            state.apply_action(state.chance_outcomes()[0][0])
            continue
        native = state._env.g
        seat = state.current_player()
        phase = native.phase.value
        kind = state._env.current_task().kind
        if kind in ("discuss", "lastword", "vote"):
            target = election_target(native, seat) if kind == "vote" else None
            decisions.append([native.round, phase, native.runoff_stage, seat, target])
            action = ("vote", target) if kind == "vote" else ("say_pass", None)
        else:
            action = night_actions[kind]
        state.apply_action(game.codec.encode(Command(*action)))
    raise RuntimeError("OpenSpiel scripted game exceeded its decision limit")


def upstream_guard_trace(can_self, can_repeat):
    import night_driver
    import night_script

    targets = []
    invalid = []
    guard = None
    last_target = None
    for target in range(-1, 12):
        session = scripted_session(12)
        game = session.game
        game.rules.guard_can_self_guard = can_self
        game.rules.guard_can_repeat = can_repeat
        guard = next(p.seat for p in game.players if p.role.value == 'guard')
        last_target = (guard + 1) % len(game.players)
        game.private[guard].guard_last = last_target
        session._nn_nodes = night_script.build({p.role.value for p in game.players}, game.round)
        session._nn_hard = set()
        for index, node in enumerate(session._nn_nodes):
            night_driver._nn_open(session, index)
            if node['id'] == 'guard':
                break
            night_driver._nn_close(session, node)
        try:
            session.act(guard, 'guard', target, None)
        except (PermissionError, ValueError):
            invalid.append(target)
        else:
            night_driver._nn_close(session, node)
            targets.append([target, game.night['guard'], game.private[guard].guard_last])
    return {'guard': guard, 'last_target': last_target, 'valid': targets, 'invalid': invalid}


def headless_guard_trace(can_self, can_repeat):
    from engine import Game, Rules, make_board
    from full_train.actions import Command
    from werewolf_spiel.game import make_game

    players = 12
    rules = Rules(guard_can_self_guard=can_self, guard_can_repeat=can_repeat)
    roles = [p.role.value for p in Game(make_board(0, players), ['human'] * players, seed=SEED).players]
    guard = roles.index('guard')
    last_target = (guard + 1) % players
    game = make_game(players, rules=rules)
    targets = []
    invalid = []
    for target in range(-1, players):
        state = game.new_initial_state()
        for role in roles:
            state.apply_action(game.role_to_action[role])
        assert state.current_player() == guard
        state._env.g.private[guard].guard_last = last_target
        action = game.codec.encode(Command('guard', target))
        if action not in state.legal_actions():
            invalid.append(target)
        else:
            state.apply_action(action)
            native = state._env.g
            targets.append([target, native.night['guard'], native.private[guard].guard_last])
    return {'guard': guard, 'last_target': last_target, 'valid': targets, 'invalid': invalid}


def collect(checkout, side):
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--side", side]
    raw = subprocess.check_output(command, cwd=checkout, encoding="utf-8")
    return json.loads(raw)


def collect_reference(root, checkout):
    if checkout is not None:
        checkout = checkout.resolve()
        commit = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
        changed = subprocess.check_output(["git", "-C", str(checkout), "diff", "--name-only", "HEAD"], text=True).strip()
        if commit != UPSTREAM or changed:
            raise ValueError(f"expected a clean tracked upstream checkout at {UPSTREAM}")
        return collect(checkout, "upstream")

    # Materialize only the pinned backend. Its Session and night_driver never
    # import the working copy's Headless or OpenSpiel code.
    archive = subprocess.check_output(["git", "archive", "--format=zip", UPSTREAM, "backend"], cwd=root)
    scratch = root / "results" / "headless"
    scratch.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="upstream-reference-", dir=scratch) as directory:
        with ZipFile(BytesIO(archive)) as source:
            source.extractall(directory)
        return collect(directory, "upstream")


def accepted_seer_differences(case, reference, actual):
    if case not in CASES or reference['roles'] != actual['roles']:
        return []
    seat = reference['seer']
    target, alternate = reference['targets']

    def private_results(investigations):
        return [investigations if player == seat else None for player in range(len(reference['roles']))]

    # The user's visibility decision is exact: the seer sees only their final
    # result at release, and no other seat sees their investigation records.
    variants = {
        'after_pick': (private_results({str(target): True}), private_results({})),
    }
    if case == 'retarget':
        variants['after_release'] = (private_results({str(target): True, str(alternate): False}),
                                     private_results({str(alternate): False}))
    if case == 'clear':
        variants['after_release'] = (private_results({str(target): True}), private_results({}))
    return [field for field, expected in variants.items()
            if (reference[field], actual[field]) == expected]


def seer_permission_violations(case, trace):
    if case not in CASES:
        return []
    target, alternate = trace['targets']
    released = {str(target): True}
    if case == 'retarget':
        released = {str(alternate): False}
    if case == 'clear':
        released = {}
    expected = {'after_pick': {}, 'after_release': released}
    return [field for field, results in expected.items()
            if trace[field] != [results if seat == trace['seer'] else None
                                for seat in range(len(trace['roles']))]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    reference_source = parser.add_mutually_exclusive_group()
    reference_source.add_argument("--upstream", type=Path)
    reference_source.add_argument("--from-git", action="store_true")
    parser.add_argument("--side", choices=("upstream", "headless"), help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.side:
        sys.path.insert(0, str(Path.cwd() / "backend"))
        run = upstream_trace if args.side == "upstream" else headless_trace
        run_full = upstream_full_trace if args.side == "upstream" else headless_full_trace
        run_guard = upstream_guard_trace if args.side == "upstream" else headless_guard_trace
        traces = {name: run(name) for name in CASES}
        traces.update({name: run_full(players) for name, players in FULL_CASES.items()})
        traces.update({name: run_guard(*switches) for name, switches in GUARD_CASES.items()})
        print(json.dumps(traces))
        return
    if args.upstream is None and not args.from_git:
        parser.error("--upstream or --from-git is required")
    root = Path(__file__).resolve().parents[1]
    try:
        reference = collect_reference(root, args.upstream)
    except ValueError as error:
        parser.error(str(error))
    actual = collect(root, "headless")
    cases = {}
    for case in (*CASES, *FULL_CASES, *GUARD_CASES):
        fields = reference[case].keys() | actual[case].keys()
        keys = [key for key in sorted(fields)
                if key not in reference[case] or key not in actual[case]
                or reference[case][key] != actual[case][key]]
        accepted = accepted_seer_differences(case, reference[case], actual[case])
        cases[case] = {"differences": keys, "accepted_differences": accepted,
                       "unexpected_differences": [key for key in keys if key not in accepted],
                       "permission_violations": seer_permission_violations(case, actual[case]),
                       "upstream": reference[case], "headless": actual[case]}
    rendered = json.dumps({"upstream_commit": UPSTREAM, "seed": SEED, "cases": cases}, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    if any(case["unexpected_differences"] or case["permission_violations"] for case in cases.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
