"""Command-line interface for tgbot-doctor."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .demo import DEMO_EXPECT, SCENARIOS, demo_transport
from .doctor import FAIL, INFO, PASS, WARN, HttpTransport, Report, diagnose, probe_endpoint, token_looks_valid

_SYMBOLS = {PASS: "[PASS]", WARN: "[WARN]", FAIL: "[FAIL]", INFO: "[INFO]"}


def render_text(report: Report) -> str:
    lines = []
    for check in report.checks:
        lines.append(f"{_SYMBOLS[check.status]} {check.title}")
        for part in check.detail.splitlines():
            if part:
                lines.append(f"       {part}")
        if check.fix:
            lines.append(f"       Fix: {check.fix}")
    lines.append("")
    lines.append(f"Likely cause: {report.likely_cause}")
    summary = report.to_dict()["summary"]
    lines.append(
        f"Summary: {summary['pass']} pass, {summary['warn']} warn, "
        f"{summary['fail']} fail")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tgbot-doctor",
        description="Diagnose why a Telegram bot is quiet. Read-only; "
                    "the token is read from the environment and never printed.")
    parser.add_argument(
        "--expect", choices=("any", "polling", "webhook"), default="any",
        help="update mode you expect the bot to be in (default: any)")
    parser.add_argument(
        "--expect-url", metavar="URL",
        help="webhook URL you expect to be registered")
    parser.add_argument(
        "--probe-endpoint", action="store_true",
        help="also GET the registered webhook URL to check reachability/TLS")
    parser.add_argument(
        "--json", action="store_true", help="print the report as JSON")
    parser.add_argument(
        "--strict", action="store_true",
        help="exit 1 on warnings as well as failures")
    parser.add_argument(
        "--timeout", type=float, default=10.0,
        help="network timeout in seconds (default: 10)")
    parser.add_argument(
        "--demo", choices=SCENARIOS, metavar="SCENARIO",
        help="run against canned data, no token needed: " + ", ".join(SCENARIOS))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.demo:
        expect = args.expect if args.expect != "any" else DEMO_EXPECT[args.demo]
        report = diagnose(demo_transport(args.demo), expect=expect,
                          expect_url=args.expect_url)
    else:
        token = (os.environ.get("TELEGRAM_BOT_TOKEN")
                 or os.environ.get("TG_BOT_TOKEN") or "").strip()
        if not token:
            print("tgbot-doctor: set TELEGRAM_BOT_TOKEN in the environment "
                  "(never paste it into chat, issues, or code).\n"
                  "No token handy? Try: tgbot-doctor --demo webhook-failing",
                  file=sys.stderr)
            return 2
        if not token_looks_valid(token):
            print("tgbot-doctor: TELEGRAM_BOT_TOKEN does not look like a bot "
                  "token (expected '<digits>:<35-ish chars>'). Continuing "
                  "anyway; Telegram will be the judge.", file=sys.stderr)
        probe = (lambda url: probe_endpoint(url, timeout=args.timeout)
                 ) if args.probe_endpoint else None
        report = diagnose(
            HttpTransport(token, timeout=args.timeout),
            expect=args.expect, expect_url=args.expect_url, probe=probe)

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_text(report))
    return report.exit_code(strict=args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
