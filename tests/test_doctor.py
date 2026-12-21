import json
import time

import pytest

from tgbot_doctor.cli import main, render_text
from tgbot_doctor.demo import demo_transport
from tgbot_doctor.doctor import (
    FAIL, PASS, WARN, ApiError, diagnose, token_looks_valid,
    translate_webhook_error,
)

NOW = 1_800_000_000.0
ME = {
    "id": 42, "is_bot": True, "first_name": "Test Bot",
    "username": "test_bot", "can_join_groups": True,
    "can_read_all_group_messages": True, "supports_inline_queries": False,
}
COMMANDS = [{"command": "start", "description": "Start"}]


def transport(me=ME, hook=None, commands=COMMANDS, description="A bot."):
    responses = {
        "getMe": me,
        "getWebhookInfo": hook if hook is not None else
        {"url": "", "pending_update_count": 0},
        "getMyCommands": commands,
        "getMyDescription": {"description": description},
    }

    def call(method):
        result = responses[method]
        if isinstance(result, Exception):
            raise result
        return result
    return call


def titles(report, status=None):
    return [c.title for c in report.checks
            if status is None or c.status == status]


# --- token handling ---

def test_token_format():
    assert token_looks_valid("123456789:" + "A" * 35)
    assert not token_looks_valid("not-a-token")
    assert not token_looks_valid("")


def test_missing_token_exits_2(monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TG_BOT_TOKEN", raising=False)
    assert main([]) == 2
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_invalid_token_is_a_failure_with_fix():
    report = diagnose(transport(me=ApiError(401, "Unauthorized")), now=NOW)
    assert report.exit_code() == 1
    assert any("401" in t for t in titles(report, FAIL))
    assert "invalid or revoked" in report.likely_cause


def test_network_error_is_sanitised():
    err = ApiError(None, "network error reaching api.telegram.org: [Errno 111]")
    report = diagnose(transport(me=err), now=NOW)
    assert report.exit_code() == 1
    assert "Cannot reach" in titles(report, FAIL)[0]


def test_rate_limit_reports_retry_after():
    report = diagnose(transport(me=ApiError(429, "Too Many Requests", 17)), now=NOW)
    assert report.exit_code() == 1
    assert "17" in report.checks[0].detail


def test_report_never_contains_token():
    report = diagnose(demo_transport("webhook-failing"), expect="webhook")
    blob = json.dumps(report.to_dict()) + render_text(report)
    assert "123456789:" not in blob


# --- mode diagnosis ---

def test_healthy_polling_passes():
    report = diagnose(transport(), expect="polling", now=NOW)
    assert report.mode == "polling"
    assert report.exit_code() == 0
    assert not report.failures and not report.warnings


def test_webhook_stealing_from_poller_is_the_likely_cause():
    hook = {"url": "https://old.example.net/hook", "pending_update_count": 3}
    report = diagnose(transport(hook=hook), expect="polling", now=NOW)
    assert report.mode == "webhook"
    assert report.exit_code() == 1
    assert "stealing updates" in report.likely_cause
    fix = [c.fix for c in report.failures][0]
    assert "deleteWebhook" in fix


def test_expected_webhook_missing():
    report = diagnose(transport(), expect="webhook", now=NOW)
    assert report.exit_code() == 1
    assert "No webhook is registered" in report.likely_cause


def test_stale_webhook_url_detected():
    hook = {"url": "https://old-tunnel.example.net/hook",
            "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook",
                      expect_url="https://bot.example.com/telegram", now=NOW)
    assert report.exit_code() == 1
    assert any("not the one you expected" in t for t in titles(report, FAIL))


def test_healthy_webhook_passes():
    hook = {"url": "https://bot.example.com/telegram",
            "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook",
                      expect_url="https://bot.example.com/telegram", now=NOW)
    assert report.exit_code() == 0
    assert not report.failures


# --- delivery health ---

def test_pending_backlog_fails():
    hook = {"url": "https://bot.example.com/hook", "pending_update_count": 250}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("backlog" in t for t in titles(report, FAIL))


def test_small_pending_only_warns_and_strict_fails():
    hook = {"url": "", "pending_update_count": 4}
    report = diagnose(transport(hook=hook), expect="polling", now=NOW)
    assert report.exit_code() == 0
    assert report.exit_code(strict=True) == 1


def test_recent_webhook_error_with_pending_fails():
    hook = {"url": "https://bot.example.com/hook", "pending_update_count": 9,
            "last_error_date": NOW - 300,
            "last_error_message": "Wrong response from the webhook: 502 Bad Gateway"}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("delivery is failing" in t for t in titles(report, FAIL))
    assert "cannot deliver" in report.likely_cause


def test_old_webhook_error_without_pending_only_warns():
    hook = {"url": "https://bot.example.com/hook", "pending_update_count": 0,
            "last_error_date": NOW - 3 * 86400,
            "last_error_message": "Connection refused"}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert not report.failures
    assert any("Last webhook error" in t for t in titles(report, WARN))


@pytest.mark.parametrize("message,fragment", [
    ("SSL error: certificate verify failed", "TLS"),
    ("Connection refused", "nothing is listening"),
    ("Read timed out", "did not answer"),
    ("Wrong response from the webhook: 503 Service Unavailable", "gateway"),
    ("Wrong response from the webhook: 401 Unauthorized", "rejected"),
    ("Wrong response from the webhook: 404 Not Found", "404"),
])
def test_webhook_error_translation(message, fragment):
    assert fragment in translate_webhook_error(message)


def test_allowed_updates_excluding_callbacks_warns():
    hook = {"url": "https://bot.example.com/hook", "pending_update_count": 0,
            "allowed_updates": ["message"]}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("callback_query" in t for t in titles(report, WARN))


# --- webhook URL sanity ---

@pytest.mark.parametrize("url,fragment", [
    ("http://bot.example.com/hook", "not HTTPS"),
    ("https://localhost/hook", "private/local"),
    ("https://192.168.1.10/hook", "private/local"),
    ("https://bot.example.com:9000/hook", "port 9000"),
])
def test_bad_webhook_urls_fail(url, fragment):
    hook = {"url": url, "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any(fragment in t for t in titles(report, FAIL))


def test_supported_webhook_port_8443_is_fine():
    hook = {"url": "https://bot.example.com:8443/hook",
            "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert not report.failures


def test_token_in_webhook_url_warns():
    url = "https://bot.example.com/123456789:" + "A" * 35
    hook = {"url": url, "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("contain a bot token" in t for t in titles(report, WARN))


# --- bot profile ---

def test_privacy_mode_explained():
    me = dict(ME, can_read_all_group_messages=False)
    report = diagnose(transport(me=me), expect="polling", now=NOW)
    assert any("Privacy mode" in t for t in titles(report, WARN))
    fix = [c.fix for c in report.warnings if "Privacy" in c.title][0]
    assert "/setprivacy" in fix


def test_cannot_join_groups_warns():
    me = dict(ME, can_join_groups=False, can_read_all_group_messages=False)
    report = diagnose(transport(me=me), expect="polling", now=NOW)
    assert any("cannot join groups" in t for t in titles(report, WARN))


def test_empty_command_menu_warns():
    report = diagnose(transport(commands=[]), expect="polling", now=NOW)
    assert any("No command menu" in t for t in titles(report, WARN))


def test_duplicate_and_invalid_commands_warn():
    commands = [{"command": "start", "description": "a"},
                {"command": "start", "description": "b"},
                {"command": "Bad-Name", "description": "c"}]
    report = diagnose(transport(commands=commands), expect="polling", now=NOW)
    assert any("Command menu has problems" in t for t in titles(report, WARN))


# --- endpoint probe ---

def test_probe_unreachable_fails():
    hook = {"url": "https://bot.example.com/hook", "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW,
                      probe=lambda url: (None, "Name or service not known"))
    assert any("unreachable" in t for t in titles(report, FAIL))


def test_probe_405_is_reachable():
    hook = {"url": "https://bot.example.com/hook", "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW,
                      probe=lambda url: (405, None))
    assert any("reachable" in t for t in titles(report, PASS))


# --- demo + CLI ---

@pytest.mark.parametrize("scenario,expected_exit", [
    ("healthy-polling", 0),
    ("webhook-failing", 1),
    ("mode-mismatch", 1),
    ("invalid-token", 1),
])
def test_demo_scenarios(scenario, expected_exit, capsys):
    assert main(["--demo", scenario]) == expected_exit
    out = capsys.readouterr().out
    assert "Likely cause:" in out
    assert "Summary:" in out


def test_demo_json_is_valid(capsys):
    assert main(["--demo", "webhook-failing", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "webhook"
    assert data["summary"]["fail"] >= 1
    assert data["bot"]["username"] == "demo_doctor_bot"


def test_demo_uses_current_time_for_error_age():
    # The failing demo's error is minutes old, so it must read as recent.
    report = diagnose(demo_transport("webhook-failing"), expect="webhook",
                      now=time.time())
    assert any("delivery is failing" in t for t in titles(report, FAIL))


# --- v0.1.1 audit fixes ---

def test_expect_url_trailing_slash_and_default_port_match():
    hook = {"url": "https://bot.example.com/telegram",
            "pending_update_count": 0}
    for expected in ("https://bot.example.com/telegram/",
                     "https://BOT.example.com:443/telegram"):
        report = diagnose(transport(hook=hook), expect="webhook",
                          expect_url=expected, now=NOW)
        assert not any("not the one you expected" in t
                       for t in titles(report, FAIL))


def test_expect_url_genuinely_different_still_fails():
    hook = {"url": "https://bot.example.com/telegram",
            "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook",
                      expect_url="https://bot.example.com/other", now=NOW)
    assert any("not the one you expected" in t for t in titles(report, FAIL))


@pytest.mark.parametrize("url", [
    "https://[::1]/telegram",
    "https://169.254.10.5/telegram",
    "https://100.64.1.1/telegram",
    "https://myhost.local/telegram",
    "https://bot.localhost/telegram",
    "https://[fd00::1]/telegram",
])
def test_non_public_webhook_hosts_fail(url):
    hook = {"url": url, "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("private/local" in t for t in titles(report, FAIL))


def test_embedded_credentials_in_webhook_url_warn():
    hook = {"url": "https://user:secret@bot.example.com/telegram",
            "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("embedded credentials" in t for t in titles(report, WARN))


def test_allowed_updates_not_warned_in_polling_mode():
    hook = {"url": "", "pending_update_count": 0,
            "allowed_updates": ["message"]}
    report = diagnose(transport(hook=hook), expect="polling", now=NOW)
    assert not any("allowed_updates" in t for t in titles(report, WARN))


def test_expect_url_invalid_port_fails_instead_of_crashing():
    hook = {"url": "https://bot.example.com/telegram",
            "pending_update_count": 0}
    for expected in ("https://bot.example.com:99999/telegram",
                     "https://bot.example.com:abc/telegram"):
        report = diagnose(transport(hook=hook), expect="webhook",
                          expect_url=expected, now=NOW)
        assert any("not the one you expected" in t
                   for t in titles(report, FAIL))


def test_registered_url_invalid_port_fails_instead_of_crashing():
    hook = {"url": "https://bot.example.com:99999/telegram",
            "pending_update_count": 0}
    report = diagnose(transport(hook=hook), expect="webhook", now=NOW)
    assert any("invalid port" in t for t in titles(report, FAIL))
