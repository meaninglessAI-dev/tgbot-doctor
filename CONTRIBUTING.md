# Contributing

Issues and pull requests are welcome.

- Keep it read-only against the Bot API. A diagnostic tool must never
  change bot state, send messages, or delete webhooks on its own.
- Never print, log, or include a token in output, errors, or tests.
  Use obviously fake tokens in fixtures.
- Zero runtime dependencies, Python 3.10+ standard library only.
- Every new check needs a fake-transport test and a concrete fix in the
  report. A finding without a next step is noise.
- Run `pytest` before opening a pull request.
