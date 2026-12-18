"""Canned Bot API transports so anyone can try the doctor without a token."""

from __future__ import annotations

import time
from typing import Any

from .doctor import ApiError, Transport

_ME = {
    "id": 123456789,
    "is_bot": True,
    "first_name": "Demo Bot",
    "username": "demo_doctor_bot",
    "can_join_groups": True,
    "can_read_all_group_messages": False,
    "supports_inline_queries": False,
}

_COMMANDS = [
    {"command": "start", "description": "Start the bot"},
    {"command": "help", "description": "Show help"},
    {"command": "today", "description": "Show today"},
]


def _transport(responses: dict[str, Any]) -> Transport:
    def call(method: str) -> Any:
        result = responses.get(method, {})
        if isinstance(result, Exception):
            raise result
        return result
    return call


def demo_transport(scenario: str) -> Transport:
    now = time.time()
    if scenario == "healthy-polling":
        return _transport({
            "getMe": dict(_ME, can_read_all_group_messages=True),
            "getWebhookInfo": {"url": "", "pending_update_count": 0},
            "getMyCommands": _COMMANDS,
            "getMyDescription": {"description": "A demo bot."},
        })
    if scenario == "webhook-failing":
        return _transport({
            "getMe": _ME,
            "getWebhookInfo": {
                "url": "https://bot.example.com/telegram",
                "pending_update_count": 137,
                "last_error_date": now - 240,
                "last_error_message": "Wrong response from the webhook: 502 Bad Gateway",
                "max_connections": 40,
            },
            "getMyCommands": _COMMANDS,
            "getMyDescription": {"description": "A demo bot."},
        })
    if scenario == "mode-mismatch":
        return _transport({
            "getMe": _ME,
            "getWebhookInfo": {
                "url": "https://old-tunnel.example.net/hook",
                "pending_update_count": 12,
            },
            "getMyCommands": [],
            "getMyDescription": {"description": ""},
        })
    if scenario == "invalid-token":
        return _transport({
            "getMe": ApiError(401, "Unauthorized"),
        })
    raise ValueError(f"unknown demo scenario: {scenario}")


SCENARIOS = ("healthy-polling", "webhook-failing", "mode-mismatch", "invalid-token")

# What the user presumably expected in each demo, so the report tells the story.
DEMO_EXPECT = {
    "healthy-polling": "polling",
    "webhook-failing": "webhook",
    "mode-mismatch": "polling",
    "invalid-token": "any",
}
