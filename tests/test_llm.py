import os, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import pytest

from jobagent import cv as cvmod
from jobagent.llm import LLM


class Block:
    type = "text"
    def __init__(self, text): self.text = text


class Msg:
    def __init__(self, text, stop): self.content, self.stop_reason = [Block(text)], stop


def make(monkeypatch, replies):
    """An LLM whose API returns the given (text, stop_reason) replies in order, recording max_tokens."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    llm = LLM({"llm": {"model": "m", "fast_model": "f"}})
    seen, it = [], iter(replies)
    def create(**kw):
        seen.append(kw["max_tokens"])
        return Msg(*next(it))
    llm.client = type("C", (), {"messages": type("M", (), {"create": staticmethod(create)})})()
    return llm, seen


def test_complete_reply_is_returned_untouched(monkeypatch):
    llm, seen = make(monkeypatch, [("Dear team, ... Kabiru", "end_turn")])
    assert llm.text("s", "u", max_tokens=500) == "Dear team, ... Kabiru" and seen == [500]


def test_reply_cut_off_at_the_limit_is_retried_with_more_room(monkeypatch):
    llm, seen = make(monkeypatch, [("Dear team, I would love to", "max_tokens"), ("Dear team, full letter. Kabiru", "end_turn")])
    assert llm.text("s", "u", max_tokens=600) == "Dear team, full letter. Kabiru" and seen == [600, 1200]


def test_reply_still_cut_off_raises_instead_of_returning_half_a_letter(monkeypatch):
    llm, seen = make(monkeypatch, [("half", "max_tokens"), ("still half", "max_tokens")])
    with pytest.raises(RuntimeError, match="cut off"):
        llm.text("s", "u", max_tokens=600)


def test_retry_counts_against_the_daily_cap(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    llm = LLM({"llm": {"model": "m", "daily_call_cap": 2}, "_workspace": str(tmp_path)})
    replies = iter([("a", "max_tokens"), ("ab", "end_turn"), ("c", "end_turn")])
    llm.client = type("C", (), {"messages": type("M", (), {"create": staticmethod(lambda **k: Msg(*next(replies)))})})()
    assert llm.text("s", "u") == "ab"                 # two calls used (original + retry)
    with pytest.raises(RuntimeError, match="Daily AI call limit"):
        llm.text("s", "u")


class Spy:
    def __init__(self): self.calls = []
    def text(self, system, user, **kw):
        self.calls.append((system, kw)); return "letter"


def test_cover_letter_asks_for_a_full_letter_with_room_to_finish():
    spy = Spy()
    cvmod.cover_letter({"name": "K"}, {"title": "Dev", "company": "Acme", "description": "d"}, spy, {"full_name": "K"})
    system, kw = spy.calls[0]
    assert "300-380 words" in system and "sign" in system.lower() and kw["max_tokens"] >= 1500


def test_cover_letter_revision_has_room_and_asks_for_the_whole_letter():
    spy = Spy()
    cvmod.revise_cover({"name": "K"}, "old letter", "make it warmer", {"title": "Dev", "company": "Acme"}, spy)
    system, kw = spy.calls[0]
    assert "complete letter" in system and kw["max_tokens"] >= 1500
