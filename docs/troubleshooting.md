# Troubleshooting

Start here:

```bash
huddle doctor --probe
```

It shows each agent as `missing`, `ready` (installed), `working` (replied to a one-line prompt)
or `not working`, with the error the CLI gave. The probe runs read-only in an empty temporary
directory.

## Setup

**`no agent CLI found on this machine`.** Install a CLI from the table in
[agents.md](agents.md), run it once by hand to sign in, then run `huddle doctor`. huddle looks
on `PATH`, then `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin`. If yours is somewhere
else, add it to `PATH` or define it in the config with a full path:
`command = ["/opt/tools/bin/mytool", "{prompt}"]`.

**An agent is `not working`.** Run the CLI by hand once in a terminal and complete its sign-in.
Most failures are an expired login. If you normally run that CLI with an API key, use
`--keep-api-keys`; by default huddle hides API key variables.

**`gemini` will not sign in.** Since June 2026 Gemini CLI takes Code Assist Standard/Enterprise
sign-ins only. Free and Google AI Pro/Ultra accounts moved to Antigravity (`agy`), which huddle
supports in `--write` runs.

**`agy printed nothing`.** Versions before 1.2.11 print nothing when stdout is not a terminal.
Update it.

## Plans

**`unknown agent 'codex'; this run has: claude`** or **`'codex' is not a formation, saved plan
or agent in this run`.** A plan can only name agents in the run's roster. Install it, pass
`-a claude,codex`, or add it to `roster` in your config. `huddle plans` lists the formations.

**`roster in huddle.toml: skipping codex (...)`.** The config roster names an agent that is not
installed. Install it (the warning gives the command) or remove it from `roster`.

**`agent 'amp' cannot be held to read-only, so it only joins runs started with --write`.**
Remove it from `-a` / `roster`, or run with `--write`.

**`agent 'amp' cannot be held to read-only, so it can only take build/fix roles`.** Even in a
`--write` run, a write-only agent may not review, attack or answer. Give that role to another
agent.

**`huddle.toml: invalid TOML: ...` or `huddle.toml: roster must be ...`.** Fix the named key in
the named file.

**`role build/fix edits files; add --write to allow that`.** The plan includes a writing role.

**`unknown role 'x'`.** `huddle plans` lists the roles, including those from your config.

**`cannot read 'x'; a member is agent[:role][*count]`.** Check the plan for stray characters.
Agent names may contain letters, digits, `_`, `.` and `-`.

**The task is a word like `doctor` or `plans`.** Those are commands. Use `huddle run -- doctor`
to send it as a task.

## During a run

**A call timed out.** The default is 1800 seconds per call. Raise it with `--timeout`, then
`huddle resume`.

**`every call in step N failed`.** Each failed call's error is printed and saved as
`calls/<tag>.FAILED.md` in the run directory. Fix the cause, then `huddle resume`.

**`<agent> returned no text`.** The CLI exited without an answer, often because it hit a usage
limit or a refusal. Check the saved call, wait for your limit to reset, and resume.

**An agent's output cannot be parsed (`no JSON in CLI output`).** Your CLI version may print a
different format from the one the adapter expects. Update the CLI, or define the agent yourself
with `command = [...]` and `output = "text"` in the config, and open an issue with the CLI's
version.

**Too many calls at once.** Members of a step run in parallel, up to `--workers` (default 8).
Lower it if a CLI rate-limits you.

**The attached files were cut.** All `--attach` text together is limited to 200 KB. Raise it
with `--attach-limit 1MB`, or attach less.

## Billing

**I was billed on an API key.** huddle hides the provider key variables listed in
[agents.md](agents.md#api-keys) unless you pass `--keep-api-keys`. A key stored inside a CLI's
own config file is not an environment variable, so huddle cannot hide it: check that CLI's
login settings.
