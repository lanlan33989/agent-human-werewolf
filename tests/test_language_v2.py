import json
import unittest
import numpy as np
from werewolf_language import (
    Utterance,EncodeRequest,PlannedMove,SpeechPlan,DecodeRequest,
    RuleEncoder,StructuredLLMEncoder,TemplateDecoder,ControlledLLMDecoder,
    FeatureSchema,FeatureProjector,LanguageRuntime)
from werewolf_language.json_backend import json_object


class TestLanguageV2(unittest.TestCase):
    def setUp(self):
        self.u=Utterance('r3_s1',1,'我昨天怀疑3号。如果2号无法解释，我明天会投2号。',round_no=3)

    def test_many_events_time_condition(self):
        def mock(_):
            return {'events':[
                {'kind':'accuse','targets':[2],'quote':'昨天怀疑3号','time_scope':'past','confidence':.92},
                {'kind':'propose_vote','targets':[1],'quote':'我明天会投2号',
                 'condition':'2号无法解释','time_scope':'future','modality':'hypothetical','confidence':.75}]}
        out=StructuredLLMEncoder(mock).encode(EncodeRequest(self.u,6))
        self.assertEqual(len(out.events),2)
        self.assertEqual(out.events[0].time_scope,'past')
        self.assertEqual(out.events[1].condition,'2号无法解释')
        self.assertEqual(out.status,'ok')

    def test_ungrounded_quote_and_hidden_evidence_rejected(self):
        fn=lambda _:{'events':[
            {'kind':'accuse','targets':[2],'quote':'3号是狼人'},
            {'kind':'accuse','targets':[2],'quote':'昨天怀疑3号','evidence_ids':['missing']},
            {'kind':'accuse','targets':[100],'quote':'昨天怀疑3号'}]}
        out=StructuredLLMEncoder(fn).encode(EncodeRequest(self.u,6))
        self.assertFalse(out.events)
        self.assertEqual(len(out.warnings),3)

    def test_unknown_act_preserved_as_other(self):
        fn=lambda _:{'events':[{'kind':'invoke_magic','targets':[],'quote':'如果2号无法解释'}]}
        out=StructuredLLMEncoder(fn).encode(EncodeRequest(self.u,6))
        self.assertEqual(out.events[0].kind,'other')
        self.assertEqual(out.events[0].attributes['original_kind'],'invoke_magic')

    def test_failed_model_not_reported_success(self):
        def fail(_):raise RuntimeError('offline')
        out=StructuredLLMEncoder(fail).encode(EncodeRequest(self.u,6))
        self.assertEqual(out.status,'fallback')
        self.assertTrue(out.raw_text)

    def test_chat_json_fence_and_response_shapes(self):
        self.assertEqual(json_object('```json\n{"events": []}\n```'),{'events':[]})
        self.assertEqual(json_object({'choices':[{'message':{'content':'{"text":"你好"}'}}]}),{'text':'你好'})
        self.assertEqual(json_object({'content':[{'text':'{"text":"你好"}'}]}),{'text':'你好'})

    def test_decoder_multiple_moves_and_public_filter(self):
        seen=[]
        def mock(msgs):
            seen.append(msgs)
            return {'text':'我怀疑3号，但请先解释昨天的表态。'}
        req=DecodeRequest(SpeechPlan((PlannedMove('accuse',(2,),evidence_ids=('x',)),
                                      PlannedMove('question',(1,))),max_chars=200),
                          speaker=1,num_players=6,
                          public_view={'seat':1,'role':'wolf','team_mates':[3],
                                       'players':[{'seat':1,'role':'wolf','alive':True}],
                                       'public_log':['昨日公布了票型']},
                          public_evidence={'x':'昨日公布了票型'})
        output=ControlledLLMDecoder(mock).render(req)
        self.assertEqual(output.status,'unchecked')
        data=json.loads(seen[0][-1]['content'])
        self.assertNotIn('role',data['public_view'])
        self.assertNotIn('team_mates',data['public_view'])
        self.assertNotIn('role',data['public_view']['players'][0])
        self.assertEqual(len(data['moves']),2)

    def test_decoder_verifier_rejects_and_fallback_is_visible(self):
        req=DecodeRequest(SpeechPlan((PlannedMove('accuse',(2,)),)),speaker=0,
                          num_players=6,public_view={'seat':0})
        dec=ControlledLLMDecoder(lambda _: {'text':'完全无关的台词'},verifier=lambda text,req:False)
        out=dec.render(req)
        self.assertEqual(out.status,'fallback')
        self.assertIn('3号',out.text)
        with self.assertRaises(ValueError):
            dec.render(DecodeRequest(SpeechPlan((PlannedMove('accuse',(2,),evidence_ids=('secret',)),)),0,6,{}))

    def test_projector_schema_and_retraining_contract(self):
        req=EncodeRequest(Utterance('u1',0,'我怀疑2号'),6)
        encoder=RuleEncoder(lexical_dim=12)
        enc=encoder.encode(req)
        proj=FeatureProjector(FeatureSchema(players=6,embedding_dim=12,encoder_version=encoder.version))
        self.assertEqual(proj.transform([enc]).shape,(proj.schema.size,))
        self.assertEqual(proj.transform([enc]).dtype,np.float32)
        with self.assertRaises(ValueError):
            FeatureProjector(FeatureSchema(6,10,encoder.version)).transform([enc])
        with self.assertRaises(ValueError):
            FeatureProjector(FeatureSchema(6,12,'another-model')).transform([enc])

    def test_runtime_idempotent_and_provenance(self):
        runtime=LanguageRuntime(RuleEncoder(),TemplateDecoder())
        request=EncodeRequest(self.u,6)
        self.assertIs(runtime.observe_actual_speech(request),runtime.observe_actual_speech(request))
        with self.assertRaises(ValueError):
            runtime.observe_actual_speech(EncodeRequest(Utterance('r3_s1',1,'different'),6))


if __name__=='__main__':unittest.main()
