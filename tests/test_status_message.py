"""Apify Console replaces a non-terminal message with "Success! Everything went according to plan."."""

import ast
from pathlib import Path

MAIN = Path(__file__).parent.parent / "src" / "main.py"


def test_closing_status_messages_are_terminal():
    calls = [
        node
        for node in ast.walk(ast.parse(MAIN.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "set_status_message"
    ]
    assert calls
    for call in calls:
        flags = {k.arg: getattr(k.value, "value", None) for k in call.keywords}
        assert flags.get("is_terminal") is True, f"line {call.lineno}: add is_terminal=True"
