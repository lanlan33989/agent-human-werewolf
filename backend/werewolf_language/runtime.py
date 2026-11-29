"""External orchestration of real utterances, not OpenSpiel search transitions."""
from __future__ import annotations
from .schema import EncodeRequest,DecodeRequest,Utterance,Encoder,Decoder,LanguageEncoding


class LanguageRuntime:
    def __init__(self,encoder:Encoder,decoder:Decoder):
        self.encoder=encoder
        self.decoder=decoder
        self.records:dict[str,LanguageEncoding]={}

    def observe_actual_speech(self,request:EncodeRequest)->LanguageEncoding:
        key=request.utterance.source_id
        if key in self.records:
            old=self.records[key]
            if old.raw_text!=request.utterance.text or old.speaker!=request.utterance.speaker:
                raise ValueError('speech ID already bound to another utterance')
            return old
        result=self.encoder.encode(request)
        if result.raw_text!=request.utterance.text or result.source_id!=key:
            raise ValueError('encoder changed the source utterance')
        self.records[key]=result
        return result

    def generate_actual_speech(self,request:DecodeRequest):
        return self.decoder.render(request)
