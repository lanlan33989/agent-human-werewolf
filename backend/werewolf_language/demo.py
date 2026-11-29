"""Pure local mock: python -m werewolf_language.demo"""
import json
from . import (Utterance,EncodeRequest,StructuredLLMEncoder,PlannedMove,
               SpeechPlan,DecodeRequest,ControlledLLMDecoder,LanguageRuntime)


def mock_model(messages):
    payload=json.loads(messages[-1]['content'])
    if 'current' in payload:
        return {'events':[{'kind':'accuse','targets':[2],
                           'quote':'我怀疑3号','confidence':0.95}]}
    return {'text':'我怀疑3号，但我还需要更多证据。'}


def main():
    runtime=LanguageRuntime(StructuredLLMEncoder(mock_model),
                            ControlledLLMDecoder(mock_model))
    plan=SpeechPlan((PlannedMove('accuse',(2,)),))
    output=runtime.generate_actual_speech(DecodeRequest(plan,0,6,{'seat':0}))
    encoded=runtime.observe_actual_speech(EncodeRequest(Utterance('g1_t1',0,output.text),6))
    print('decoder status:',output.status,'utterance:',output.text)
    print('encoder status:',encoded.status,'events:',encoded.as_dict()['events'])
    print('embedding type:',encoded.embedding_kind,'dimensions:',len(encoded.embedding))


if __name__=='__main__':main()
