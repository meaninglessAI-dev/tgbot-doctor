"""Core diagnostics for tgbot-doctor.

Everything here is read-only against the Telegram Bot API. The token is
only ever used to build the API URL inside the transport; it is never
included in a report, an error message, or JSON output.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

PASS = "pass"
WARN = "warn"
FAIL = "fail"
INFO = "info"

_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_COMMAND_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_TELEGRAM_WEBHOOK_PORTS = {443, 80, 88, 8443}
def _is_non_public_host(host: str) -> bool:
    """True for hosts Telegram's servers cannot deliver to.

    Covers localhost / *.local names and any IP literal that is not
    globally routable (loopback, RFC1918, link-local, CGNAT, ULA...).
    urlparse strips the brackets from IPv6 hosts, so a regex looking
    for "[::1]" would never match; parse the address instead.
    """
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith((".local", ".localhost")):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def _safe_port(parsed) -> tuple[Optional[int], bool]:
    """(port, valid). urlparse raises ValueError on a bad port; a typo'd
    --expect-url must read as a FAIL, not crash the doctor."""
    try:
        return parsed.port, True
    except ValueError:
        return None, False


def _normalize_url(url: str) -> str:
    """Canonical form for comparing registered vs expected webhook URL.

    A trailing slash, host casing, or an explicit default port should
    not read as "updates go somewhere else".
    """
    parsed = urllib.parse.urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if ":" in host:  # IPv6 literal needs its brackets back
        host = f"[{host}]"
    port, valid = _safe_port(parsed)
    if not valid:
        # Keep it distinct from any real URL so the comparison FAILs.
        return f"{scheme}://{host}:invalid-port{parsed.path}"
    if (scheme, port) in (("https", 443), ("http", 80)):
        port = None
    netloc = host if port is None else f"{host}:{port}"
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunparse((scheme, netloc, path, "", parsed.query, ""))


class ApiError(Exception):
    """A Bot API call failed. Messages never contain the token or URL."""

    def __init__(self, status: Optional[int], description: str,
                 retry_after: Optional[float] = None) -> None:
        super().__init__(description)
        self.status = status
        self.description = description
        self.retry_after = retry_after


Transport = Callable[[str], Any]
Probe = Callable[[str], tuple[Optional[int], Optional[str]]]


class HttpTransport:
    """Calls Bot API methods over HTTPS using only the standard library."""

    def __init__(self, token: str, timeout: float = 10.0,
                 api_base: str = "https://api.telegram.org") -> None:
        self._token = token
        self._timeout = timeout
        self._api_base = api_base.rstrip("/")

    def __call__(self, method: str) -> Any:
        url = f"{self._api_base}/bot{self._token}/{method}"
        request = urllib.request.Request(
            url, headers={"User-Agent": "tgbot-doctor/0.1"})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            payload = _safe_json(exc.read())
            raise _api_error(exc.code, payload) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ApiError(None, f"network error reaching api.telegram.org: {reason}") from None
        if not payload.get("ok"):
            raise _api_error(payload.get("error_code"), payload)
        return payload.get("result")


def _safe_json(raw: bytes) -> dict:
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        return data if isinstance(data, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def _api_error(status: Optional[int], payload: dict) -> ApiError:
    description = str(payload.get("description") or f"HTTP {status}")
    retry_after = (payload.get("parameters") or {}).get("retry_after")
    return ApiError(status, description, retry_after)


def probe_endpoint(url: str, timeout: float = 10.0) -> tuple[Optional[int], Optional[str]]:
    """GET a webhook URL to check reachability/TLS. Opt-in only.

    Returns (status, error). A GET is not a Telegram delivery; many
    handlers answer 404/405 to it, which still proves the endpoint is
    reachable over TLS.
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": "tgbot-doctor/0.1"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, None
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, str(getattr(exc, "reason", exc))


@dataclass
class Check:
    status: str
    title: str
    detail: str = ""
    fix: str = ""


@dataclass
class Report:
    bot: dict = field(default_factory=dict)
    mode: str = "unknown"  # polling | webhook | unknown
    checks: list[Check] = field(default_factory=list)
    likely_cause: str = ""

    def add(self, status: str, title: str, detail: str = "", fix: str = "") -> None:
        self.checks.append(Check(status, title, detail, fix))

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARN]

    def exit_code(self, strict: bool = False) -> int:
        if self.failures:
            return 1
        if strict and self.warnings:
            return 1
        return 0

    def to_dict(self) -> dict:
        return {
            "bot": self.bot,
            "mode": self.mode,
            "likely_cause": self.likely_cause,
            "checks": [
                {"status": c.status, "title": c.title,
                 "detail": c.detail, "fix": c.fix}
                for c in self.checks
            ],
            "summary": {
                "pass": sum(1 for c in self.checks if c.status == PASS),
                "warn": len(self.warnings),
                "fail": len(self.failures),
            },
        }


def token_looks_valid(token: str) -> bool:
    return bool(_TOKEN_RE.match(token.strip()))


def translate_webhook_error(message: str) -> str:
    """Turn Telegram's last_error_message into a plain-language cause."""
    text = message.lower()
    if "ssl" in text or "certificate" in text or "tls" in text:
        return "TLS problem: Telegram could not verify your endpoint's certificate."
    if "connection refused" in text:
        return "Connection refused: nothing is listening at the webhook address."
    if "timed out" in text or "timeout" in text:
        return "Timeout: your endpoint did not answer Telegram in time."
    if "502" in text or "503" in text or "504" in text:
        return "Your server or proxy answered with a gateway error (502/503/504)."
    if "401" in text or "403" in text:
        return "Your endpoint rejected Telegram's delivery (401/403) — check secret-token verification and auth middleware."
    if "404" in text:
        return "Your endpoint returned 404 — the webhook path is probably wrong or the route is not registered."
    if "wrong response" in text:
        return "Your endpoint answered, but not with a success status Telegram accepts."
    if "host" in text and ("resolve" in text or "not found" in text or "name" in text):
        return "Telegram could not resolve the webhook hostname."
    return "Telegram could not deliver to your webhook endpoint."


def _age_text(seconds: float) -> str:
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} h ago"
    return f"{seconds / 86400:.1f} days ago"


def diagnose(transport: Transport, *, expect: str = "any",
             expect_url: Optional[str] = None, now: Optional[float] = None,
             probe: Optional[Probe] = None) -> Report:
    """Run all checks against a Bot API transport and return a Report."""
    now = time.time() if now is None else now
    report = Report()

    # --- getMe: is the token alive, and what kind of bot is it? ---
    try:
        me = transport("getMe") or {}
    except ApiError as exc:
        if exc.status == 401:
            report.add(FAIL, "Token rejected (401)",
                       "Telegram does not accept this token. It is wrong, "
                       "revoked, or from a different bot.",
                       "Check TELEGRAM_BOT_TOKEN, or revoke and reissue it "
                       "with @BotFather (/revoke, then /token).")
            report.likely_cause = "The bot token is invalid or revoked."
        elif exc.status == 429:
            report.add(FAIL, "Rate limited by Telegram (429)",
                       f"Retry after {exc.retry_after or 'a few'} seconds.",
                       "Wait, then run the doctor again. If this repeats, "
                       "something is calling the Bot API in a tight loop.")
            report.likely_cause = "Telegram is rate-limiting this bot."
        elif exc.status is None:
            report.add(FAIL, "Cannot reach api.telegram.org", exc.description,
                       "Check this machine's network, DNS, proxy, and firewall.")
            report.likely_cause = "This machine cannot reach the Telegram Bot API."
        else:
            report.add(FAIL, f"getMe failed ({exc.status})", exc.description)
            report.likely_cause = "The Bot API rejected the first check."
        return report

    username = me.get("username") or "(no username)"
    report.bot = {
        "id": me.get("id"),
        "username": username,
        "first_name": me.get("first_name"),
        "can_join_groups": bool(me.get("can_join_groups")),
        "can_read_all_group_messages": bool(me.get("can_read_all_group_messages")),
        "supports_inline_queries": bool(me.get("supports_inline_queries")),
    }
    report.add(PASS, f"Token valid — bot is @{username}",
               f"Bot id {me.get('id')}, name {me.get('first_name')!r}.")

    if not me.get("can_join_groups"):
        report.add(WARN, "Bot cannot join groups",
                   "can_join_groups is false, so the bot cannot be added to groups.",
                   "Enable it with @BotFather: /setjoingroups.")
    if me.get("can_join_groups") and not me.get("can_read_all_group_messages"):
        report.add(WARN, "Privacy mode is on (normal, but explains group silence)",
                   "In groups the bot only sees commands, mentions, and replies "
                   "to itself — not ordinary messages.",
                   "If the bot must read all group messages, disable privacy "
                   "mode with @BotFather: /setprivacy. Then remove and re-add "
                   "the bot to the group.")

    # --- getWebhookInfo: polling or webhook, and is delivery healthy? ---
    try:
        hook = transport("getWebhookInfo") or {}
    except ApiError as exc:
        report.add(FAIL, "getWebhookInfo failed", exc.description)
        report.likely_cause = "Could not read the bot's update-delivery state."
        return report

    url = (hook.get("url") or "").strip()
    report.mode = "webhook" if url else "polling"
    pending = int(hook.get("pending_update_count") or 0)
    last_error = hook.get("last_error_message") or ""
    last_error_date = hook.get("last_error_date")

    if url:
        report.add(INFO, "Update mode: webhook", f"Telegram pushes updates to {url}")
        _check_webhook_url(report, url)
        if expect == "polling":
            report.add(FAIL, "Mode mismatch: webhook is set, you expected polling",
                       "While a webhook is registered, getUpdates fails with "
                       "409 Conflict and a polling bot stays silent. A stale "
                       "webhook from an old deploy or tunnel steals every update.",
                       "Delete it: call deleteWebhook, then start your poller. "
                       "Add drop_pending_updates=true to discard the backlog.")
            report.likely_cause = "A webhook is stealing updates from your polling bot."
        if expect_url and _normalize_url(url) != _normalize_url(expect_url):
            report.add(FAIL, "Webhook URL is not the one you expected",
                       f"Registered: {url}\nExpected:   {expect_url}",
                       "Re-register with setWebhook using the expected URL, "
                       "or find what keeps overwriting it (old deploy, tunnel, "
                       "another instance).")
            report.likely_cause = "Updates are being pushed to a different URL than you expect."
    else:
        report.add(INFO, "Update mode: polling",
                   "No webhook is registered; your process must call getUpdates.")
        if expect == "webhook":
            report.add(FAIL, "Mode mismatch: no webhook, you expected webhook",
                       "Telegram is not pushing updates anywhere.",
                       "Register one with setWebhook (public HTTPS URL plus a "
                       "secret_token), or switch your bot to long polling.")
            report.likely_cause = "No webhook is registered, so nothing receives updates."
        elif expect == "polling":
            report.add(PASS, "Polling mode confirmed",
                       "If the bot is still quiet, the usual causes are: the "
                       "process is not running, or a second instance with the "
                       "same token is polling (409 Conflict) and stealing updates.")

    if pending == 0:
        report.add(PASS, "No pending updates", "pending_update_count is 0.")
    elif pending < 100:
        report.add(WARN, f"{pending} pending update(s)",
                   "Updates are waiting undelivered. Telegram keeps them for "
                   "at most 24 hours.",
                   "If the count grows between runs, delivery or polling is broken.")
    else:
        report.add(FAIL, f"{pending} pending updates — backlog",
                   "A large backlog means updates are not being consumed. "
                   "Telegram drops them after 24 hours.",
                   "Fix delivery/polling first; consider drop_pending_updates "
                   "when re-registering so the bot does not replay stale messages.")
        if not report.likely_cause:
            report.likely_cause = "Updates are piling up undelivered."

    if last_error:
        age = now - float(last_error_date) if last_error_date else None
        age_text = f" ({_age_text(age)})" if age is not None else ""
        detail = f"{translate_webhook_error(last_error)}\nTelegram said: {last_error}{age_text}"
        recent = age is not None and age < 3600
        if url and (pending > 0 or recent):
            report.add(FAIL, "Webhook delivery is failing", detail,
                       "Fix the endpoint, then re-register the webhook. Note: "
                       "last_error_message is not cleared by successful "
                       "deliveries — only by setting or deleting the webhook.")
            if not report.likely_cause or "piling up" in report.likely_cause:
                report.likely_cause = "Telegram cannot deliver updates to your webhook."
        else:
            report.add(WARN, "Last webhook error on record", detail,
                       "This may be stale: Telegram does not clear it when "
                       "deliveries recover. Re-register the webhook to reset it.")

    # allowed_updates is webhook config; in polling mode the
    # poller's own getUpdates call decides, so don't warn there.
    allowed = hook.get("allowed_updates")
    if url and allowed is not None:
        missing = [u for u in ("message", "callback_query") if u not in allowed]
        if missing:
            report.add(WARN, "allowed_updates excludes " + ", ".join(missing),
                       f"Registered allowed_updates: {allowed}. Updates of the "
                       "excluded types will never arrive — a common reason "
                       "buttons or messages seem ignored.",
                       "Re-register the webhook without allowed_updates, or "
                       "include every type your bot handles.")

    if probe is not None and url:
        status, error = probe(url)
        if error:
            report.add(FAIL, "Webhook endpoint unreachable (probe)", error,
                       "Check DNS, TLS certificate, firewall, and that the "
                       "server is running.")
            if not report.likely_cause:
                report.likely_cause = "The webhook endpoint cannot be reached."
        elif status is not None and status >= 500:
            report.add(FAIL, f"Webhook endpoint answered HTTP {status} (probe)",
                       "The endpoint is reachable but erroring.",
                       "Check your server logs for the probe request.")
        else:
            report.add(PASS, f"Webhook endpoint reachable (probe: HTTP {status})",
                       "A GET probe is not a Telegram delivery; 404/405 here "
                       "can still be healthy.")

    # --- Command menu and profile ---
    try:
        commands = transport("getMyCommands") or []
    except ApiError:
        commands = None
    if commands is not None:
        if not commands:
            report.add(WARN, "No command menu registered",
                       "getMyCommands is empty, so users see no / command list.",
                       "Register commands with setMyCommands at startup.")
        else:
            names = [str(c.get("command", "")) for c in commands]
            invalid = [n for n in names if not _COMMAND_RE.match(n)]
            duplicates = sorted({n for n in names if names.count(n) > 1})
            if invalid or duplicates:
                report.add(WARN, "Command menu has problems",
                           (f"Invalid names: {invalid}. " if invalid else "") +
                           (f"Duplicates: {duplicates}." if duplicates else ""),
                           "Command names must be 1-32 chars of a-z, 0-9, _.")
            else:
                report.add(PASS, f"Command menu registered ({len(names)} commands)",
                           ", ".join("/" + n for n in names))

    try:
        description = (transport("getMyDescription") or {}).get("description") or ""
        if not description:
            report.add(INFO, "No bot description set",
                       "The profile page shown before /start is empty.",
                       "Set one with @BotFather: /setdescription.")
    except ApiError:
        pass

    if not report.likely_cause:
        if report.failures:
            report.likely_cause = report.failures[0].title + "."
        elif report.mode == "polling":
            report.likely_cause = (
                "Telegram-side state looks healthy. If the bot is quiet, check "
                "that exactly one process is polling with this token and read "
                "its logs — a second poller causes 409 Conflicts and silence.")
        else:
            report.likely_cause = (
                "Telegram-side state looks healthy. If the bot is quiet, check "
                "your endpoint's logs for deliveries and secret-token rejections.")
    return report


def _check_webhook_url(report: Report, url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        report.add(FAIL, "Webhook URL is not HTTPS",
                   f"Scheme is {parsed.scheme!r}; Telegram requires HTTPS.",
                   "Put the endpoint behind TLS and re-register.")
    host = parsed.hostname or ""
    if parsed.username or parsed.password:
        report.add(WARN, "Webhook URL contains embedded credentials",
                   "Anyone who sees this URL (logs, screenshots, issues) "
                   "gets the username/password in it.",
                   "Remove them and verify deliveries with the "
                   "secret_token header instead.")
    if _is_non_public_host(host):
        report.add(FAIL, "Webhook URL points at a private/local address",
                   f"Host {host!r} is not reachable from Telegram's servers.",
                   "Use a public hostname (deploy, or a tunnel for development).")
    port, valid = _safe_port(parsed)
    if not valid:
        report.add(FAIL, "Webhook URL has an invalid port",
                   "The port in the registered URL is not a valid "
                   "port number, so Telegram cannot deliver to it.",
                   "Re-register with setWebhook using a valid URL "
                   "(port 443, 80, 88, or 8443).")
    elif port is not None and port not in _TELEGRAM_WEBHOOK_PORTS:
        report.add(FAIL, f"Webhook port {port} is not supported by Telegram",
                   "Telegram only delivers to ports 443, 80, 88, and 8443.",
                   "Move the endpoint to 443 (or 8443) and re-register.")
    if re.search(r"\d{5,}:[A-Za-z0-9_-]{30,}", url):
        report.add(WARN, "Webhook URL appears to contain a bot token",
                   "Anyone who sees this URL can impersonate the bot.",
                   "Rotate the token with @BotFather and use a secret_token "
                   "header instead of embedding secrets in the URL.")
