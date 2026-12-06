"""Thin wrapper around the Anthropic API with JSON-mode helpers."""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any

_usage_lock = threading.Lock()


class LLM:
    def __init__(self, cfg: dict[str, Any]):
        import anthropic

        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("Set ANTHROPIC_API_KEY in your environment.")
        self.client = anthropic.Anthropic(api_key=key)
        self.cfg = cfg
        self.model = cfg["llm"]["model"]
        self.fast_model = cfg["llm"].get("fast_model", self.model)

    def _charge(self) -> None:
        """Per-person daily call cap (everyone shares one API key). Only applies to workspace configs."""
        ws = self.cfg.get("_workspace")
        if not ws:
            return
        cap = int(self.cfg.get("llm", {}).get("daily_call_cap", 400))
        f, today = Path(ws) / "usage.json", date.today().isoformat()
        with _usage_lock:
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                d = {}
            if d.get("date") != today:
                d = {"date": today, "calls": 0}
            if d["calls"] >= cap:
                raise RuntimeError(f"Daily AI call limit ({cap}) reached for this account; it resets tomorrow.")
            d["calls"] += 1
            f.write_text(json.dumps(d))

    def text(self, system: str, user: str, *, fast: bool = False, max_tokens: int = 4000) -> str:
        self._charge()
        for attempt in range(2):
            if attempt:
                self._charge()
            r = self.client.messages.create(
                model=self.fast_model if fast else self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            if getattr(r, "stop_reason", None) != "max_tokens":
                return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
            max_tokens = min(max_tokens * 2, 8000)       # the reply hit the limit mid-sentence: retry once with more room
        raise RuntimeError("The AI's reply was cut off even after retrying with more room. Try a shorter request.")

    def json(self, system: str, user: str, *, fast: bool = False, max_tokens: int = 4000) -> Any:
        out = self.text(
            system + "\n\nRespond with a single valid JSON value only. No prose, no code fences.",
            user, fast=fast, max_tokens=max_tokens,
        )
        return parse_json(out)


def parse_json(s: str) -> Any:
    s = s.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", s, re.S)
        if m:
            return json.loads(m.group(1))
        raise
