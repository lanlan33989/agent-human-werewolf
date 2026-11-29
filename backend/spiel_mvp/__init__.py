"""Prototype: original Werewolf Game -> pure decision bridge -> OpenSpiel, with language I/O."""
from .protocol import GameAdapter, SemanticEvent, SpeechPlan
from .language import RuleEncoder, StructuredLLMEncoder, TemplateDecoder, ControlledLLMDecoder
from .bridge import Werewolf4Bridge
__all__ = ["GameAdapter", "SemanticEvent", "SpeechPlan", "RuleEncoder",
           "StructuredLLMEncoder", "TemplateDecoder", "ControlledLLMDecoder", "Werewolf4Bridge"]
