"""Wire your provider's existing chat_messages implementation here.

The dummy function is intentional. It validates the callback contract and
can be replaced with e.g. lambda messages: LLM.chat_messages(messages, timeout=30).
"""
import json
from .language import StructuredLLMEncoder, ControlledLLMDecoder
from .protocol import SpeechPlan


def mocked_chat(messages):
    inp = json.loads(messages[-1]["content"])
    if "text" in inp:  # encoder
        return json.dumps({"events": [{"kind": "accuse", "target": 2,
                                        "quote": "怀疑3号", "confidence": 0.9}]},
                          ensure_ascii=False)
    if "plan" in inp:  # decoder
        target = inp["plan"]["target"]
        return json.dumps({"text": f"我怀疑{target + 1}号，想听听他的解释。"},
                          ensure_ascii=False)
    raise AssertionError("unexpected prompt")


def main():
    encoder = StructuredLLMEncoder(mocked_chat)
    result = encoder.encode(0, "我怀疑3号。", "g1_r1_s0", 4)
    print("encoder events:", result["events"])
    decoder = ControlledLLMDecoder(mocked_chat)
    text = decoder.render(SpeechPlan("accuse", 2),
                          {"seat": 0, "round": 1, "players": [{"seat": i}
                                                                for i in range(4)]})
    print("decoder text:", text)


if __name__ == "__main__":
    main()
