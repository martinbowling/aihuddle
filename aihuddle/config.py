"""Optional config file: named agents, extra roles, saved plans, default roster.

Read from ~/.config/aihuddle/config.toml, then ./huddle.toml (which wins), or from --config.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .agents import Agent, AgentError, builtin_agents, custom_agent
from .plan import ROLES, Role


def global_config() -> Path:
    return Path.home() / ".config/aihuddle/config.toml"


class ConfigError(ValueError):
    """A config file that cannot be read or holds a value of the wrong type."""


@dataclass
class Config:
    agents: dict[str, Agent]
    roles: dict[str, Role]
    plans: dict[str, str] = field(default_factory=dict)
    roster: list[str] = field(default_factory=list)
    default_plan: str = ""
    sources: dict[str, str] = field(default_factory=dict)  # "roster" / "default_plan" -> the file it came from
    warnings: list[str] = field(default_factory=list)


TOP_KEYS = ("roster", "default_plan", "agents", "roles", "plans")
ROLE_KEYS = {"prompt": str, "kind": str, "sees": str, "writes": bool, "gate": bool, "leads": bool, "fanout": bool}
AGENT_KEYS = {"cli": str, "command": list, "model": str, "effort": str, "instructions": str, "model_args": list,
              "read_args": list, "write_args": list, "output": str, "readonly_ok": bool, "install": str, "note": str}
CHOICES = {"kind": ("answer", "aux"), "sees": ("work", "all", "none")}
TYPE_NAMES = {str: "a string", bool: "true or false", list: "a list of strings", dict: "a table"}


def _need(ok: bool, f: Path, key: str, what: str) -> None:
    if not ok:
        raise ConfigError(f"{f}: {key} must be {what}")


def _strings(val) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)


def _check(f: Path, data: dict, warnings: list[str]) -> None:
    """Check the type of every known key in one config file; note unknown top-level keys."""
    for key in data:
        if key not in TOP_KEYS:
            warnings.append(f"{f}: unknown key {key!r} ignored (known: {', '.join(TOP_KEYS)})")
    if "roster" in data:
        _need(_strings(data["roster"]), f, "roster", 'a list of agent names, e.g. roster = ["claude", "codex"]')
    if "default_plan" in data:
        _need(isinstance(data["default_plan"], str), f, "default_plan", 'a string, e.g. default_plan = "panel"')
    for table in ("agents", "roles", "plans"):
        if table in data:
            _need(isinstance(data[table], dict), f, table, f"a table, e.g. [{table}]")
    for name, spec in data.get("plans", {}).items():
        _need(isinstance(spec, str), f, f"plans.{name}", 'a plan string, e.g. "claude > codex:review"')
    for name, spec in data.get("roles", {}).items():
        key = f"roles.{name}"
        _need(isinstance(spec, (str, dict)), f, key, "a string (its instructions) or a table with prompt = \"...\"")
        if isinstance(spec, dict):
            if unknown := sorted(set(spec) - set(ROLE_KEYS)):
                raise ConfigError(f"{f}: {key}: unknown keys {unknown}; known: {', '.join(ROLE_KEYS)}")
            _need(isinstance(spec.get("prompt"), str), f, f"{key}.prompt", "a string (the role's instructions)")
            for k, val in spec.items():
                _need(isinstance(val, ROLE_KEYS[k]), f, f"{key}.{k}", TYPE_NAMES[ROLE_KEYS[k]])
                if k in CHOICES:
                    _need(val in CHOICES[k], f, f"{key}.{k}", " or ".join(repr(c) for c in CHOICES[k]))
    for name, spec in data.get("agents", {}).items():
        key = f"agents.{name}"
        _need(isinstance(spec, dict), f, key, "a table")
        for k, val in spec.items():
            if k not in AGENT_KEYS:
                continue  # custom_agent names unknown keys
            want = AGENT_KEYS[k]
            _need(_strings(val) if want is list else isinstance(val, want), f, f"{key}.{k}",
                  'a list of strings, e.g. command = ["mytool", "{prompt}"]' if k == "command" else TYPE_NAMES[want])
        if "command" in spec:
            _need(bool(spec["command"]), f, f"{key}.command", "a non-empty list of strings")


def _read(f: Path) -> dict:
    try:
        return tomllib.loads(f.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{f}: invalid TOML: {e}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"{f}: cannot read it: {getattr(e, 'strerror', None) or e}") from None


def load(path: str | None = None, cwd: str | None = None) -> Config:
    files = [Path(path)] if path else [global_config(), Path(cwd or ".") / "huddle.toml"]
    if path and not files[0].is_file():
        raise FileNotFoundError(f"config file not found: {path}")
    data: dict = {}
    sources: dict[str, str] = {}
    warnings: list[str] = []
    for f in files:
        if f.is_file():
            one = _read(f)
            _check(f, one, warnings)
            for key, val in one.items():
                data[key] = {**data.get(key, {}), **val} if isinstance(val, dict) else val
                sources[key] = str(f)
            for name in one.get("agents", {}):
                sources[f"agents.{name}"] = str(f)
    agents = builtin_agents()
    for name, spec in data.get("agents", {}).items():
        try:
            agents[name] = custom_agent(name, spec, agents)
        except AgentError as e:
            raise ConfigError(f"{sources[f'agents.{name}']}: {e}") from None
    roles = dict(ROLES)
    for name, spec in data.get("roles", {}).items():
        roles[name] = Role(name, spec) if isinstance(spec, str) else Role(name, **spec)
    return Config(agents, roles, dict(data.get("plans", {})), list(data.get("roster", [])),
                  data.get("default_plan", ""), sources, warnings)


def starter(agents: dict[str, Agent]) -> str:
    """A starter config: the agents found here as the roster, plus commented examples to copy."""
    ready = [n for n, a in agents.items() if a.available and a.readonly_ok]
    write_only = [n for n, a in agents.items() if a.available and not a.readonly_ok]
    lead = ready[0] if ready else "claude"
    others = ready[1:] or ["codex", "gemini"]
    q = json.dumps  # a TOML basic string is a JSON string for anything we write here
    lines = [
        "# aihuddle config. Read from ~/.config/aihuddle/config.toml, then ./huddle.toml (which wins).",
        "# Every agent runs on its own CLI's sign-in (your subscription); see `huddle doctor`.",
        "",
        "# The agents a run uses when you do not pass -a, in order. The first one is the lead.",
        "# Every agent listed must be installed. While roster and default_plan stay commented out, huddle uses",
        "# every installed agent, and the panel plan once you have two or more (solo with one).",
    ]
    pin = "" if len(ready) > 1 else "# "  # with one agent, leave them out so a CLI installed later joins by itself
    if ready:
        lines.append(f"{pin}roster = [{', '.join(q(n) for n in ready)}]")
    else:
        lines.append("# No agent CLI was found on this machine. Install one, then list it here, e.g. roster = [\"claude\"]")
    if write_only:
        lines.append(f"# Also installed, but only usable with --write: {', '.join(write_only)}")
    lines += [
        "",
        "# The plan a run uses when you do not pass -p: a formation name (`huddle plans`) or a plan string.",
        f"{pin}default_plan = {q('panel' if len(ready) > 1 else 'solo')}",
        "",
        f"# A built-in CLI under a new name, with its own model and standing instructions. Use it like any agent: -p \"deep > {others[0]}\"",
        "# [agents.deep]",
        f"# cli = {q(lead)}",
        "# model = \"opus\"",
        "# instructions = \"Be thorough. Cite file paths and line numbers.\"",
        "",
        "# Your own role. Use it as agent:security in a plan.",
        "# [roles]",
        "# security = \"Look for security holes: injection, secrets in code, unchecked input. Rank them by impact.\"",
        "",
        "# A saved plan. Run it with -p review.",
        "# [plans]",
        f"# review = {q(f'{lead} > ' + ' + '.join(f'{n}:attack' for n in others) + f' > {lead}:rewrite')}",
    ]
    return "\n".join(lines) + "\n"
