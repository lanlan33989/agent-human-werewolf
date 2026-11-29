"""Strategic plan to language generation. Side-effect-free and SDK-neutral.

Call only for committed real-game speech, outside OpenSpiel tree search.
The verifier is optional: model success does NOT imply semantic verification.
"""
from __future__ import annotations
import json
from typing import Callable
from .schema import DecodeRequest, SpeechOutput
from .json_backend import json_object

PUBLIC_FIELDS=frozenset({
    'seat','round','phase','board','board_fact','players','public_log',
    'vote_patterns','speech_progress','runoff','suspicion','stances',
    'stances_history','rules',
})


class TemplateDecoder:
    version='template-v2'

    def render(self,request:DecodeRequest)->SpeechOutput:
        parts=[]
        for move in request.plan.moves:
            ts='、'.join(str(t+1)+'号' for t in move.targets)
            if move.kind=='accuse' and ts:
                text=f'我目前怀疑{ts}，希望听到解释。'
            elif move.kind=='defend' and ts:
                text=f'我暂时支持{ts}的观点，仍需要证据。'
            elif move.kind=='claim_role' and move.role_claim:
                text=f'我声明自己是{move.role_claim}。'
            elif move.kind=='propose_vote' and ts:
                text=f'我建议本轮投{ts}。'
            elif move.kind=='question' and ts:
                text=f'我想请{ts}回答我的疑问。'
            elif move.kind=='retract':
                text='我撤回之前的部分判断。'
            elif move.kind=='pass':
                text='目前信息不足，我暂不作更多判断。'
            elif move.content:
                # Content is a strategic hint, NOT a trusted public fact.
                text='我会继续核对相关信息。'
            else:
                text='我需要继续观察局势。'
            if move.condition:
                text='如果情况成立，'+text
            parts.append(text)
        sentence=' '.join(parts) or '我暂时没有更多信息。'
        if len(sentence)>request.plan.max_chars:
            sentence=sentence[:max(0,request.plan.max_chars-1)]+'。'
        return SpeechOutput(sentence,'fallback',self.version,('deterministic_template',))


class IntentChineseDecoder:
    """Verbalize one selected public move in a controlled Chinese grammar."""

    version = 'intent-zh-v1'
    role_labels = {'wolf': '狼人', 'villager': '村民', 'witch': '女巫', 'seer': '预言家',
                   'hunter': '猎人', 'guard': '守卫', 'idiot': '白痴'}

    def _move(self, request):
        if request.plan.audience != 'public' or len(request.plan.moves) != 1:
            raise ValueError('intent-zh-v1 requires one public move')
        move = request.plan.moves[0]
        if move.kind in ('accuse', 'defend'):
            if len(move.targets) != 1 or not 0 <= move.targets[0] < request.num_players:
                raise ValueError('invalid speech target')
        elif move.kind != 'pass' and not (move.kind == 'claim_role' and move.role_claim in self.role_labels):
            raise ValueError(f'unsupported speech move: {move.kind}')
        return move

    def render(self, request: DecodeRequest) -> SpeechOutput:
        move = self._move(request)
        if move.kind in ('accuse', 'defend'):
            seat = move.targets[0] + 1
            if move.kind == 'accuse':
                text = f'我怀疑{seat}号。请说说你的判断依据。'
            else:
                text = f'我支持{seat}号。之后有新信息，我会重新判断。'
        elif move.kind == 'claim_role':
            text = f'我声明自己是{self.role_labels[move.role_claim]}。'
        else:
            text = '我先听其他人的意见。'
        if len(text) > request.plan.max_chars:
            raise ValueError('speech exceeds plan length')
        return SpeechOutput(text, 'ok', self.version)


class ControlledIntentDecoder(IntentChineseDecoder):
    """Two wordings for the same four public intents and no additional facts."""

    templates = {
        'concise-zh-v1': ('我怀疑{seat}号。', '我支持{seat}号。', '我声明自己是{role}。', '过。'),
        'dialogue-zh-v1': ('我怀疑{seat}号。{seat}号，你愿意回应吗？',
                           '我支持{seat}号。{seat}号，请说说你的理由。',
                           '我声明自己是{role}，欢迎大家提问。', '我先听一轮，欢迎大家继续讨论。'),
    }

    def __init__(self, version):
        self.version = version

    def render(self, request: DecodeRequest) -> SpeechOutput:
        move = self._move(request)
        accuse, defend, claim, idle = self.templates[self.version]
        if move.kind in ('accuse', 'defend'):
            text = (accuse if move.kind == 'accuse' else defend).format(seat=move.targets[0] + 1)
        elif move.kind == 'claim_role':
            text = claim.format(role=self.role_labels[move.role_claim])
        else:
            text = idle
        if len(text) > request.plan.max_chars:
            raise ValueError('speech exceeds plan length')
        return SpeechOutput(text, 'ok', self.version)


class ControlledLLMDecoder:
    def __init__(self, chat_fn:Callable, model_name='llm', verifier:Callable|None=None):
        self.chat_fn=chat_fn
        self.verifier=verifier  # optional: (text, DecodeRequest) -> bool
        self.fallback=TemplateDecoder()
        self.version=f'controlled-v2:{model_name}'

    def render(self,request:DecodeRequest)->SpeechOutput:
        if not 0<=request.speaker<request.num_players:
            raise ValueError('invalid speaker')
        for move in request.plan.moves:
            if any(type(t) is not int or not 0<=t<request.num_players for t in move.targets):
                raise ValueError('invalid plan targets')
            if any(eid not in request.public_evidence for eid in move.evidence_ids):
                raise ValueError('plan uses evidence not visible to speaker')
        # Public-only context by construction. Speaker's role, investigations,
        # teammate list, and current secret ballot must never be passed implicitly.
        safe_view={k:v for k,v in request.public_view.items() if k in PUBLIC_FIELDS}
        safe_view['players']=[{k:p.get(k) for k in ('seat','display','alive','flipped')
                              if k in p} for p in (safe_view.get('players') or [])]
        moves=[{'kind':m.kind,'targets':list(m.targets),'role_claim':m.role_claim,
                'evidence_ids':list(m.evidence_ids),'condition':m.condition,
                'content':m.content} for m in request.plan.moves]
        visible_evidence={eid:request.public_evidence[eid] for m in request.plan.moves
                          for eid in m.evidence_ids}
        history=[{'speaker':u.speaker,'text':u.text,'round':u.round_no}
                  for u in request.visible_history[-12:] if u.audience=='public']
        system=("你是游戏中的发言生成器。把给定的多项战略表达意图写成自然流畅的一段话，"
                "不要添加未经授权的验人结果、身份真相或其他未给出的事实。"
                "引用证据只能来自visible_evidence，不得擅自透露私有信息。"
                "输出且只输出JSON对象 {\"text\": \"...\"}。"
                "没有足够信息时表达不确定，不需要强行做结论。")
        prompt={'speaker':request.speaker,'moves':moves,'style':request.plan.style,
                'language':request.plan.language,'max_chars':request.plan.max_chars,
                'public_view':safe_view,'public_evidence':visible_evidence,
                'public_history':history}
        try:
            result=json_object(self.chat_fn([
                {'role':'system','content':system},
                {'role':'user','content':json.dumps(prompt,ensure_ascii=False,default=str)},
            ]))
            text=result.get('text')
            if not isinstance(text,str) or not text.strip():
                raise ValueError('empty text')
            text=text.strip()
            if len(text)>request.plan.max_chars or any(x in text for x in ('\x00','<|system|>')):
                raise ValueError('unsafe length or token')
            status='unchecked'
            if self.verifier is not None:
                if not self.verifier(text,request):
                    raise ValueError('semantic verifier rejected output')
                status='verified'
            return SpeechOutput(text,status,self.version)
        except Exception as exc:
            backup=self.fallback.render(request)
            return SpeechOutput(backup.text,'fallback',self.version,
                                ('generation_failure:'+type(exc).__name__,))
