"""Headless, full-role decision scheduler over the ORIGINAL backend.engine.Game.

No HTTP, Session, TTS, LLM, PrePool, or clock here. Every game-changing
operation delegates to public engine.Game methods. Wolves exchange proposals
before submitting their choices. Each role commits once per decision window.
"""
from __future__ import annotations
import copy
import json
from dataclasses import dataclass
from typing import Any, Callable

from .actions import Command, ActionCodec
from .observations import encode_view, obs_size, public_view, ROLES

HEADLESS_PROTOCOL = "headless_no_retract_v1"
NIGHT_DECISIONS = ('guard','wolf','witch_heal','witch_poison','seer')
PRESENTATION_NODES = ('open','dawn','seer_result','seer_close')


@dataclass(frozen=True)
class Task:
    stage: str
    kind: str
    actor: int


class FullWerewolfEnv:
    """Wraps original Game; `reset()` returns state at first decision.

    To support a new role, register its stage schedule/handler while keeping
    concrete effect and validity checks in engine.Game. Unknown game stages
    are rejected instead of being silently dropped.
    """
    def __init__(self, players: int=6, seed: int=0, *, max_rounds: int=14,
                 max_actions: int=1500, rules: Any=None, board: Any=None,
                 extra_commands: tuple[Command,...]=(),
                 stage_handlers: dict[str, Any] | None=None,
                 assigned_roles: tuple[str, ...] | None=None,
                 speech_decoders: tuple[str, ...] | None=None):
        from engine import Game, Role, make_board
        self.seed=seed
        self.board=board if board is not None else make_board(0,players)
        if self.board.roles.count(Role.SEER) > 1:
            raise ValueError('the stock Headless investigation window supports one seer')
        self.players=len(self.board.roles)
        from .speech import decoder_seats
        self.speech_decoders = decoder_seats(speech_decoders, self.players)
        self.max_rounds=max_rounds
        self.max_actions=max_actions
        self.rules=rules
        self.role_names=tuple(role.value for role in Role)
        self.codec=ActionCodec(self.players,extra=extra_commands,
                               claim_roles=self.role_names)
        self.stage_handlers=stage_handlers or {}
        self.g=Game(self.board,['ai']*self.players,seed=seed,rules=rules)
        if assigned_roles is not None:
            # The originating Game remains the only rule engine. We replace only
            # initial role allocation so pyspiel's EXPLICIT chance tree owns it.
            from collections import Counter
            if len(assigned_roles) != self.players:
                raise ValueError('assigned_roles length does not match the board')
            if Counter(assigned_roles) != Counter(r.value for r in self.board.roles):
                raise ValueError('assigned_roles do not match the original board')
            for p, role in zip(self.g.players, assigned_roles):
                p.role = Role(role)
            wolves = [p.seat for p in self.g.players if p.role.is_wolf]
            for p in self.g.players:
                self.g.private[p.seat].team_mates = (
                    [w for w in wolves if w != p.seat] if p.role.is_wolf else [])
        self.g.start()
        self._night_round=None
        self._night_seq=[]
        self._night_i=0
        self._tasks: list[Task] | None=None
        self._acting: Task | None=None
        self.own_history=[[] for _ in range(self.players)]
        self.decision_count=0
        self.truncated=False
        self.events=[]
        self._last_phase_key=None
        self._advance()

    @property
    def num_actions(self): return self.codec.size

    @property
    def observation_size(self): return obs_size(self.players,self.role_names)

    def clone(self): return copy.deepcopy(self)

    def is_terminal(self): return self.truncated or self.g.phase.value=='ended'

    def returns(self):
        if not self.is_terminal() or self.truncated: return [0.0]*self.players
        return [1.0 if ('wolf' if p.role.is_wolf else 'good')==self.g.winner else -1.0
                for p in self.g.players]

    def current_actor(self):
        if self.is_terminal(): return None
        assert self._acting is not None, f'no actor, phase={self.g.phase}'
        return self._acting.actor

    def current_task(self): return self._acting

    def observation(self, player: int):
        if not 0<=player<self.players: raise ValueError(player)
        result=encode_view(self.visible_view(player), self.g.speeches,
                           self.players,self.role_names)
        if result.size != self.observation_size:
            raise AssertionError(f'observation shape {result.size} != {self.observation_size}')
        return result

    def visible_view(self,player:int):
        view=public_view(self.g,player)
        view['decision_kind']=(self._acting.kind if self._acting and
                               self._acting.actor==player else None)
        return view

    def information_state(self,player:int):
        """Visible public transcript plus all own moves (no global history() leak)."""
        return json.dumps({'view':self.visible_view(player),
                           'public_speeches':list(self.g.speeches),
                           'own_decisions':self.own_history[player]},
                          sort_keys=True,ensure_ascii=False,default=str)

    def _night_order(self):
        import night_script
        # This import is mandatory: missing real phase definitions must fail fast.
        nodes=night_script.build({p.role.value for p in self.g.players},self.g.round)
        names=[nd['id'] for nd in nodes]
        unrecognized=[n for n in names if n not in NIGHT_DECISIONS
                      and n not in PRESENTATION_NODES and n not in self.stage_handlers]
        if unrecognized:
            raise NotImplementedError('Register new night stages before training: '+str(unrecognized))
        return [n for n in names if n in NIGHT_DECISIONS or n in self.stage_handlers]

    def _new_night(self):
        self._night_round=self.g.round
        self._night_seq=self._night_order()
        self._night_i=0
        self._tasks=None

    def _make_tasks(self,stage):
        g=self.g
        alive=lambda role: [p.seat for p in g.alive if p.role.value==role]
        if stage=='guard': return [Task(stage,'guard',s) for s in alive('guard')]
        if stage=='wolf':
            w=alive('wolf')
            return ([Task(stage,'wolf_pick',s) for s in w]
                    +[Task(stage,'wolf_finalize',s) for s in w if len(w)>1])
        if stage=='witch_heal': return [Task(stage,'witch_heal',s) for s in alive('witch')]
        if stage=='witch_poison': return [Task(stage,'witch_poison',s) for s in alive('witch')]
        if stage=='seer':
            return [Task(stage,'seer_pick',s) for s in alive('seer')]
        return list(self.stage_handlers[stage].tasks(g))

    def _finish_stage(self,stage):
        g=self.g
        f={'guard':'settle_guard_window','wolf':'settle_wolf_window',
           'witch_heal':'settle_witch_heal','witch_poison':'settle_witch_poison',
           'seer':'settle_seer_window'}.get(stage)
        if f: getattr(g,f)()
        else: self.stage_handlers[stage].settle(g)
        self.events.append(('stage_resolved',g.round,stage))

    def _commands(self, task:Task)->list[Command]:
        g=self.g
        kind=task.kind
        seat=task.actor
        alive=[p.seat for p in g.alive]
        if kind=='guard':
            valid=[s for s in alive
                   if (g.rules.guard_can_self_guard or s!=seat)
                   and (g.rules.guard_can_repeat or g.private[seat].guard_last!=s)]
            return [Command('guard',s) for s in valid]+[Command('guard',-1)]
        if kind=='wolf_pick': return [Command('kill',s) for s in alive]+[Command('kill',-1)]
        if kind=='wolf_finalize':
            if seat not in (g.night.get('wolf_points') or {}): return []
            return [Command('confirm')]+[Command('revise',s) for s in alive]+[Command('revise',-1)]
        if kind=='witch_heal':
            victim=g.knife_target()
            cmds=[Command('pass')]
            if victim is not None and g.private[seat].potions['heal']:
                cmds.append(Command('heal',victim))
            return cmds
        if kind=='witch_poison':
            cmds=[Command('pass')]
            used_heal=g.night.get('heal') not in (None,-1)
            if g.private[seat].potions['poison'] and not used_heal:
                cmds += [Command('poison',s) for s in alive]
            return cmds
        if kind=='seer_pick':
            return [Command('investigate',s) for s in alive]+[Command('skip')]
        if kind=='shoot': return [Command('shoot',s) for s in alive]+[Command('shoot',-1)]
        if kind in ('discuss','lastword'):
            other=[s for s in alive if s!=seat]
            return ([Command('say_pass')]
                    +[Command('accuse',s) for s in other]
                    +[Command('defend',s) for s in other]
                    +[Command('claim',r) for r in range(len(self.role_names))])
        if kind=='vote':
            candidates=g.runoff_candidates if g.runoff_stage==2 else alive
            return [Command('vote',s) for s in candidates if g.player(s).alive]+[Command('vote',-1)]
        if task.stage in self.stage_handlers:
            return list(self.stage_handlers[task.stage].commands(g,task))
        raise NotImplementedError(f'No legal actions for {task}')

    def legal_actions(self,player:int):
        if self.is_terminal() or player!=self.current_actor(): return []
        cmds=self._commands(self._acting)
        result=[self.codec.encode(c) for c in cmds]
        if not result or len(set(result))!=len(result):
            raise AssertionError(f'empty/duplicate legal actions: {self._acting}')
        return result

    def _speak(self,seat:int,cmd:Command):
        g=self.g
        from .speech import render_speech
        text = render_speech(self.speech_decoders[seat], cmd, seat,
                             self.players, self.role_names)
        g.log_speech(seat,text)
        return text

    def _execute(self,task:Task,cmd:Command):
        g=self.g
        kind=task.kind
        seat=task.actor
        if kind=='guard': g.night_guard(seat,cmd.target)
        elif kind=='wolf_pick': g.night_kill(seat,cmd.target)
        elif kind=='wolf_finalize':
            if cmd.kind=='revise':g.night_kill(seat,cmd.target)
            g.night_confirm(seat)
        elif kind=='witch_heal':
            if cmd.kind=='heal':g.night_heal(seat,cmd.target)
            else:g.night_decline(seat)
        elif kind=='witch_poison':
            if cmd.kind=='poison':g.night_poison(seat,cmd.target)
            else:g.night_decline(seat)
        elif kind=='seer_pick':
            if cmd.kind=='skip':
                g.night_skip_investigate(seat)
            else:
                g.night_investigate(seat,cmd.target)
                g.night_seer_confirm(seat)
        elif kind=='shoot':g.night_shoot(seat,cmd.target)
        elif kind=='discuss':
            self._speak(seat,cmd)
            g.end_speech()
        elif kind=='lastword':
            self._speak(seat,cmd)
            g.end_lastword()
        elif kind=='vote':g.cast_vote(seat,cmd.target)
        else:self.stage_handlers[task.stage].apply(g,task,cmd)

    def apply(self,player:int,action_id:int):
        if player!=self.current_actor() or action_id not in self.legal_actions(player):
            raise ValueError('illegal actor/action')
        task=self._acting
        cmd=self.codec.decode(action_id)
        self._execute(task,cmd)
        self.own_history[player].append({'round':self.g.round,
                                          'phase':task.stage,'kind':task.kind,
                                          'action':{'kind':cmd.kind,'target':cmd.target}})
        self.events.append(('decision',self.g.round,task.stage,player,cmd.kind,cmd.target))
        self.decision_count+=1
        self._acting=None
        if self.g.phase.value=='night':
            assert self._tasks and self._tasks[0]==task
            self._tasks.pop(0)
        self._advance()

    def _advance(self):
        """Execute deterministic boundaries until a single player decision."""
        g=self.g
        for _ in range(200):
            if g.phase.value=='ended':self._acting=None;return
            if g.round>self.max_rounds or self.decision_count>=self.max_actions:
                self.truncated=True;self._acting=None;return
            phase=g.phase.value
            phase_key=(g.round,phase,int(getattr(g,'runoff_stage',0)))
            if phase_key!=self._last_phase_key:
                self.events.append(('phase',*phase_key))
                self._last_phase_key=phase_key
            if phase=='night':
                if self._night_round!=g.round:self._new_night()
                if self._night_i==len(self._night_seq):
                    g.resolve_night()
                    self._tasks=None
                    continue
                stage=self._night_seq[self._night_i]
                g.night['stage']=stage
                if self._tasks is None:self._tasks=self._make_tasks(stage)
                while self._tasks and not self._commands(self._tasks[0]):
                    self._tasks.pop(0)
                if self._tasks:
                    self._acting=self._tasks[0]
                    return
                self._finish_stage(stage)
                self._night_i+=1
                self._tasks=None
                continue
            if phase=='shoot':
                if g.shooter is not None:
                    self._acting=Task('shoot','shoot',g.shooter)
                    return
                raise RuntimeError('shoot phase missing shooter')
            if phase=='dawn':
                lw=g.pending_lastwords()
                if lw:g.open_lastwords(lw,'discuss')
                else:g.open_discuss()  # original random speaking plan + direction
                continue
            if phase=='lastword':
                speaker=g.current_lastword()
                if speaker is not None:
                    self._acting=Task('lastword','lastword',speaker)
                    return
                g.end_lastwords()  # sets DAWN or EXILE, further processing by loop
                continue
            if phase=='discuss':
                speaker=g.current_speaker()
                if speaker is not None:
                    self._acting=Task('discuss','discuss',speaker)
                    return
                g.open_vote()
                continue
            if phase=='vote':
                nextv=next((s for s in g.vote_order if g.can_vote(s) and s not in g.votes),None)
                if nextv is not None:
                    self._acting=Task('vote','vote',nextv)
                    return
                g.resolve_vote()  # handles runoff / shoot / exile / terminal
                continue
            if phase=='exile':
                lw=g.pending_lastwords()
                if lw:g.open_lastwords(lw,'night')
                else:g.next_night()
                continue
            raise NotImplementedError(f'unknown Game.phase={phase}')
        raise RuntimeError('automatic phase transition failed to converge')

    def step(self,action_id:int):
        who=self.current_actor()
        self.apply(who,action_id)
        return self.is_terminal(),self.returns()

    def metadata(self):
        return {'players':self.players,'board_key':self.board.key,
                'headless_protocol':HEADLESS_PROTOCOL,
                'rules':dict(vars(self.g.rules)),'seed':self.seed,
                'winner':self.g.winner,'truncated':self.truncated,
                'round':self.g.round,'decisions':self.decision_count}
