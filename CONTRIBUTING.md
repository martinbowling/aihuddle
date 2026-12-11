# Contributing

Thanks for helping. aihuddle is small on purpose; these rules keep it that way.

## Ground rules

- **Standard library only.** No third-party imports, in the package or the tests. Python 3.11
  is the oldest supported version (it is where `tomllib` arrived).
- **Read-only stays the default.** Only roles with `writes = True` may edit files, and only
  when the user passes `--write`. A new adapter must have a read-only mode the CLI enforces, or
  set `readonly_ok=False` so it only joins `--write` runs.
- **Subscriptions, not keys.** Never add code that reads, stores or sends API keys. If a CLI
  bills a key from an environment variable, add that variable to `API_KEY_VARS` (or to
  `AGENT_KEY_VARS` for that CLI only) in `aihuddle/agents.py`.
- **Plain English.** User-facing text is short and literal: say what happened and what to do
  next. No emojis.

## Layout

| File | What it does |
|---|---|
| `aihuddle/agents.py` | the built-in CLIs (`BUILTINS`), one adapter per CLI, and `invoke()` |
| `aihuddle/plan.py` | roles, formations, and the plan grammar |
| `aihuddle/engine.py` | runs the steps, builds prompts, passes work along, resumes sessions |
| `aihuddle/store.py` | the run directory, resuming, finding past runs |
| `aihuddle/config.py` | the TOML config and `huddle init`'s starter file |
| `aihuddle/cli.py` | the commands and their options |
| `tests/fake_agent.py` | a stand-in agent executable the tests drive |

## Running the tests

```bash
python3 -m unittest discover -s tests
```

The tests run the real `huddle` command against `tests/fake_agent.py`, so they need no agent
CLIs, no sign-ins and no network. CI runs them on Linux and macOS with Python 3.11, 3.12 and
3.13, and checks that every file in `examples/` loads.

To try your working copy by hand:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -e .
```

## Adding or fixing a CLI adapter

1. Check the CLI's own `--help` for its headless mode, JSON output, model and effort flags,
   read-only or sandbox mode, write mode, and session resume.
2. Add an entry to `BUILTINS` with the executable, an install hint, and `confidence="verified"`
   only if you checked the flags against a real install.
3. Write the adapter: it returns a `Call` with the argv, the stdin text (or `None` if the prompt
   is an argument), a parser that returns `{"text", "session", "usage", "note"}` and raises
   `AgentError` on failure, and any environment changes.
4. Add it to `ADAPTERS`, and to `SESSION_CLIS` if the parser returns a session id that a later
   turn can resume.
5. Add tests in `tests/test_adapters.py` for the argv in read-only, write and resume turns, and
   for parsing real sample output, including an error.
6. Update the agents tables in `README.md` and `docs/agents.md`.

## Pull requests

- One change per pull request, with a test that fails without it.
- Run the test suite before you push.
- If you change a command, an option, a role or a formation, update the README and `docs/` in
  the same pull request.
- Never commit API keys, tokens, or run directories (`~/.aihuddle`).

## Reporting a bug

Include `huddle --version`, the output of `huddle doctor`, your OS, the plan you ran, and the
relevant `calls/*.FAILED.md` from the run directory (remove anything private first). If a CLI's
output could not be parsed, include that CLI's version.
