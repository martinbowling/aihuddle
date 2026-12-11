# Example configs

Copy one to your project as `huddle.toml`, or to `~/.config/aihuddle/config.toml` to use it
everywhere, then edit the roster to match the CLIs you have (`huddle agents`).

| File | For |
|---|---|
| [solo-dev.toml](solo-dev.toml) | one developer with Claude Code and Codex: Claude answers, Codex checks |
| [review-team.toml](review-team.toml) | a team that wants every change attacked by several agents, with custom `security` and `tests` roles |
| [research.toml](research.toml) | investigations: a cheaper model for the scouting calls, and a `sources` role that checks claims |

See the plans and roles a file defines:

```bash
huddle plans --config examples/review-team.toml
```

Resolve its default plan without running anything (every CLI in its roster must be installed):

```bash
huddle "Why do uploads over 2 GB fail?" --config examples/solo-dev.toml --dry-run
```
