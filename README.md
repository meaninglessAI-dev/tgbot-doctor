# tgbot-doctor

**Why is my Telegram bot quiet?**

A Telegram bot that stops responding gives you almost nothing to go on:
the process looks healthy, the logs are empty, and the failure is usually
on Telegram's side of the fence — a stale webhook stealing updates from
your poller, deliveries failing with a 502, a backlog quietly expiring,
privacy mode hiding group messages, or a revoked token.

`tgbot-doctor` asks Telegram directly, translates what it finds into
plain language, and tells you the exact fix. It is **read-only**, runs
**locally**, and your **token is never printed** — you never paste it
into a website.

```text
$ tgbot-doctor --demo webhook-failing
[PASS] Token valid — bot is @demo_doctor_bot
       Bot id 123456789, name 'Demo Bot'.
[WARN] Privacy mode is on (normal, but explains group silence)
       In groups the bot only sees commands, mentions, and replies to itself — not ordinary messages.
       Fix: If the bot must read all group messages, disable privacy mode with @BotFather: /setprivacy. Then remove and re-add the bot to the group.
[INFO] Update mode: webhook
       Telegram pushes updates to https://bot.example.com/telegram
[FAIL] 137 pending updates — backlog
       A large backlog means updates are not being consumed. Telegram drops them after 24 hours.
       Fix: Fix delivery/polling first; consider drop_pending_updates when re-registering so the bot does not replay stale messages.
[FAIL] Webhook delivery is failing
       Your server or proxy answered with a gateway error (502/503/504).
       Telegram said: Wrong response from the webhook: 502 Bad Gateway (4 min ago)
       Fix: Fix the endpoint, then re-register the webhook. Note: last_error_message is not cleared by successful deliveries — only by setting or deleting the webhook.
[PASS] Command menu registered (3 commands)
       /start, /help, /today

Likely cause: Telegram cannot deliver updates to your webhook.
Summary: 2 pass, 1 warn, 2 fail
```

## Quick start

Python 3.10+, zero dependencies.

```bash
pipx install git+https://github.com/meaninglessAI-dev/tgbot-doctor
# or: pip install git+https://github.com/meaninglessAI-dev/tgbot-doctor

export TELEGRAM_BOT_TOKEN="..."   # from @BotFather; env only, never commit it
tgbot-doctor
```

Tell it what you expect, and it will call out the mismatch that causes
most silent bots:

```bash
tgbot-doctor --expect polling
tgbot-doctor --expect webhook --expect-url https://bot.example.com/telegram
tgbot-doctor --expect webhook --probe-endpoint   # also GET the webhook URL
tgbot-doctor --json                              # machine-readable report
tgbot-doctor --strict                            # warnings fail too (CI)
```

No token handy? Run the canned scenarios:

```bash
tgbot-doctor --demo healthy-polling
tgbot-doctor --demo webhook-failing
tgbot-doctor --demo mode-mismatch
tgbot-doctor --demo invalid-token
```

## What it checks

| Check | Why it matters |
| --- | --- |
| Token validity (`getMe`) | 401 means wrong/revoked token; 429 means something is hammering the API |
| Webhook vs polling mode | A registered webhook makes `getUpdates` fail with 409 — the classic silent polling bot |
| Expected webhook URL | Catches stale tunnels and old deploys still receiving your updates |
| Pending update backlog | Undelivered updates expire after 24 hours |
| Last delivery error, translated | 502, TLS, connection refused, timeout, 401/403, 404 — with age and fix |
| Webhook URL sanity | HTTPS, public host, Telegram's supported ports (443/80/88/8443), token leaked into the URL |
| `allowed_updates` | Excluding `callback_query` is why buttons seem ignored |
| Privacy mode / group joining | Explains why the bot hears commands in groups but not ordinary messages |
| Command menu | Empty, duplicate, or invalid `/` commands |
| Endpoint probe (opt-in) | Reachability and TLS of the registered webhook URL |

Every finding comes with a concrete fix, and the report ends with a
single **likely cause** so you know where to start.

## Exit codes

- `0` — no failures (warnings allowed unless `--strict`)
- `1` — at least one failure found
- `2` — could not run (for example, no token in the environment)

That makes it usable as a deploy or CI gate:

```bash
tgbot-doctor --expect webhook --expect-url "$WEBHOOK_URL" --strict
```

## Security

- The token is read from `TELEGRAM_BOT_TOKEN` (or `TG_BOT_TOKEN`) only.
  It is never printed, logged, or included in JSON output or errors.
- Only read-only Bot API methods are called: `getMe`, `getWebhookInfo`,
  `getMyCommands`, `getMyDescription`. Nothing is changed, sent, or deleted.
- `--probe-endpoint` is opt-in and sends one plain GET to your webhook URL.
- Zero dependencies; standard library only. The whole tool is small
  enough to read before you trust it with a token.

## Honest limits

- It cannot see your process or logs. If Telegram-side state is healthy
  and the bot is still quiet, the report says so and points at the usual
  suspects — most often a second instance polling with the same token.
- Telegram does not clear `last_error_message` when deliveries recover,
  so an old error with zero pending updates is reported as a warning,
  not a failure.
- A GET probe is not a Telegram delivery; a healthy handler may answer
  404/405 to it. The probe proves reachability and TLS, nothing more.

## Development

```bash
git clone https://github.com/meaninglessAI-dev/tgbot-doctor
cd tgbot-doctor
pip install -e . pytest
pytest
```

52 tests cover the diagnosis rules with fake transports — no token or
network needed.

## Origin

Built from operating the Telegram channel of
[Aboard Agent](https://github.com/meaninglessAI-dev/aboard-agent), where
every one of these failure modes showed up for real: polling/webhook
conflicts, 429s, secret-token verification, and a bot that was quiet for
reasons its own logs could not see.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
