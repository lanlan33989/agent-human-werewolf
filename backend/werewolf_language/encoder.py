"""Evidence-grounded, multi-event language encoders for an external agent loop."""
from __future__ import annotations
import hashlib
import json
import math
import re
from typing import Callable, Any
from .schema import (ACTS, EncodeRequest, LanguageEncoding, SemanticEvent,
                     SCHEMA_VERSION)
from .json_backend import json_object


def lexical_embedding(text: str, dim=64) -> tuple[float, ...]:
    """Deterministic lexical baseline. It does not represent contextual meaning."""
    if dim < 1:
        raise ValueError('dim must be positive')
    v = [0.0] * dim
    toks = re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9]+", text)
    for tok in toks + [a + b for a,b in zip(toks, toks[1:])]:
        h = hashlib.sha256(tok.encode()).digest()
        v[int.from_bytes(h[:4], "little") % dim] += (1 if h[4] & 1 else -1)
    norm = math.sqrt(sum(z*z for z in v)) or 1.0
    return tuple(z/norm for z in v)


def _embedding(text, fn, dim):
    if fn is None:
        return lexical_embedding(text, dim), "lexical_hash"
    vec = tuple(float(x) for x in fn(text))
    if not vec or not all(math.isfinite(x) for x in vec):
        raise ValueError("invalid embedding from provider")
    return vec, "provider"


class RuleEncoder:
    version = "rule-v2"
    def __init__(self, embedding_fn=None, lexical_dim=64):
        self.embedding_fn=embedding_fn
        self.lexical_dim=lexical_dim

    def encode(self, request: EncodeRequest) -> LanguageEncoding:
        text=request.utterance.text
        ev=[]
        # A deliberate conservative baseline. Questions, sarcasm and nuanced
        # negations remain raw text, not fabricated semantic claims.
        for kind, pattern in (
            ("accuse", r"(?:我怀疑|我指控|我认为)(\d+)号"),
            ("defend", r"(?:我支持|我相信|我保护)(\d+)号"),
            ("propose_vote", r"(?:我建议投|今天投|我想投)(\d+)号"),
        ):
            for m in re.finditer(pattern, text):
                target=int(m.group(1))-1
                if 0 <= target < request.num_players:
                    ev.append(SemanticEvent(request.utterance.source_id,
                                request.utterance.speaker,kind,(target,),m.group(0),1.0))
        emb,emb_kind=_embedding(text,self.embedding_fn,self.lexical_dim)
        return LanguageEncoding(request.utterance.source_id,text,
            request.utterance.speaker,tuple(ev),emb,emb_kind,self.version,"ok")


class StructuredLLMEncoder:
    """Configurable JSON extraction. No provider, model, or fixed embedding width.

    `chat_fn` may return a JSON string, parsed JSON dict, or supported provider
    response. Custom/unknown acts are retained as `other` with their subtype.
    """
    def __init__(self,chat_fn:Callable,embedding_fn=None,model_name="llm",
                 lexical_dim=64,max_events=32,max_history=12):
        self.chat_fn=chat_fn
        self.embedding_fn=embedding_fn
        self.lexical_dim=lexical_dim
        self.max_events=max_events
        self.max_history=max_history
        self.version=f"structured-v2:{model_name}"
        self.fallback=RuleEncoder(lexical_dim=lexical_dim)

    def _parse_events(self, payload, request):
        rows=payload.get('events',[])
        if not isinstance(rows,list):
            raise ValueError('events must be a list')
        errors=[]
        parsed=[]
        u=request.utterance
        for idx,row in enumerate(rows[:self.max_events]):
            if not isinstance(row,dict):
                errors.append(f'event_{idx}:not_object');continue
            quote=str(row.get('quote') or '')
            if not quote or quote not in u.text:
                errors.append(f'event_{idx}:ungrounded_quote');continue
            kind=str(row.get('kind') or 'other').strip()
            attrs=row.get('attributes') or {}
            if not isinstance(attrs,dict):
                attrs={}
            if kind not in ACTS:
                attrs={**attrs,'original_kind':kind[:80]}
                kind='other'
            targets=row.get('targets',None)
            if targets is None:
                t=row.get('target')
                targets=[] if t is None else [t]
            if not isinstance(targets,list) or any(type(t) is not int or t<0 or t>=request.num_players for t in targets):
                errors.append(f'event_{idx}:invalid_targets');continue
            try:
                conf=float(row.get('confidence',0.5))
            except (TypeError,ValueError):
                errors.append(f'event_{idx}:invalid_confidence');continue
            if not math.isfinite(conf):
                errors.append(f'event_{idx}:nonfinite_confidence');continue
            evrefs=row.get('evidence_ids') or []
            if not isinstance(evrefs,list) or any(not isinstance(x,str) for x in evrefs):
                errors.append(f'event_{idx}:invalid_evidence');continue
            pol=str(row.get('polarity','affirm'))
            mod=str(row.get('modality','statement'))
            tm=str(row.get('time_scope','current'))
            if pol not in ('affirm','negate','uncertain') or mod not in ('statement','question','hypothetical','promise') or tm not in ('current','past','future','unspecified'):
                errors.append(f'event_{idx}:invalid_modality');continue
            # Evidence pointers must refer to the public history supplied to the
            # encoder. Never accept fabricated citations from the model.
            known={h.source_id for h in request.visible_history}
            if any(x not in known for x in evrefs):
                errors.append(f'event_{idx}:unknown_evidence');continue
            try:
                json.dumps(attrs,ensure_ascii=False)
            except (TypeError,ValueError):
                errors.append(f'event_{idx}:invalid_attributes');continue
            parsed.append(SemanticEvent(u.source_id,u.speaker,kind,
                tuple(dict.fromkeys(targets)),quote,max(0.,min(1.,conf)),
                pol,mod,tm,str(row.get('condition') or '')[:600],tuple(evrefs),
                str(row.get('value') or '')[:600],attrs))
        if len(rows)>self.max_events:
            errors.append('events_truncated')
        return tuple(parsed),tuple(errors)

    def encode(self,request:EncodeRequest)->LanguageEncoding:
        u=request.utterance
        if not (0 <= u.speaker < request.num_players):
            raise ValueError('invalid speaker')
        hist=[{'source_id':h.source_id,'speaker':h.speaker,'text':h.text,
               'round':h.round_no,'phase':h.phase} for h in request.visible_history[-self.max_history:]]
        system=("你是狼人杀语言证据结构化器，不是裁判。只提取说话者在当前发言中表达的主张，"
                "不能推断真实身份、真伪或获胜概率。一个句子可有多个事件。"
                "区别过去/现在/未来、假设、否定、不确定、问句和引用他人说法。"
                "不要把被引用观点误当说话者本人的肯定立场。"
                "输出JSON对象，events数组每项字段：kind,targets(0起始数组),quote(必须是当前文本原样片段),"
                "confidence(抽取置信度),polarity(affirm/negate/uncertain),"
                "modality(statement/question/hypothetical/promise),time_scope(current/past/future/unspecified),"
                "condition,evidence_ids(仅允许所给历史source_id),value,attributes。"
                "kind可选: "+', '.join(sorted(ACTS))+'。无法确认时返回空数组，不要虚构。')
        msg=[{'role':'system','content':system},
             {'role':'user','content':json.dumps({'current':{'source_id':u.source_id,'speaker':u.speaker,
                         'text':u.text,'round':u.round_no,'phase':u.phase},
                         'num_players':request.num_players,'visible_history':hist,
                         'context':dict(request.context)},ensure_ascii=False,default=str)}]
        warnings=[]
        status='ok'
        try:
            payload=json_object(self.chat_fn(msg))
            events,errors=self._parse_events(payload,request)
            warnings.extend(errors)
        except (Exception,) as exc:
            # Fail visibly, preserve raw text. An unavailable model is not a
            # successful semantic interpretation.
            events=self.fallback.encode(request).events
            status='fallback'
            warnings.append('model_failure:'+type(exc).__name__)
        try:
            emb,kind=_embedding(u.text,self.embedding_fn,self.lexical_dim)
        except Exception as exc:
            emb,kind=lexical_embedding(u.text,self.lexical_dim),'lexical_hash'
            warnings.append('embedding_fallback:'+type(exc).__name__)
        return LanguageEncoding(u.source_id,u.text,u.speaker,events,emb,kind,
                                self.version,status,tuple(warnings))
