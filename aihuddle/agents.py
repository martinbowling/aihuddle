"""Local agent CLIs: what is installed, how to run each one headless, how to read its output."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, NamedTuple

# Env vars that would make a CLI bill an API key instead of the user's own subscription or sign-in.
# They are hidden from every CLI unless --keep-api-keys is given.
API_KEY_VARS = (
    "ANTHROPIC_API_KEY",                     # claude, opencode, crush, goose
    "OPENAI_API_KEY",                        # codex, qwen, opencode, crush, goose
    "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",   # codex
    "GEMINI_API_KEY", "GOOGLE_API_KEY",      # gemini, crush
    "DASHSCOPE_API_KEY", "QWENCLOUD_API_KEY", "QWENCLOUD_TOKEN_PLAN_API_KEY", "BAILIAN_TOKEN_PLAN_API_KEY",  # qwen
    "COPILOT_PROVIDER_API_KEY", "COPILOT_PROVIDER_BEARER_TOKEN", "COPILOT_PROVIDER_BASE_URL",  # copilot BYOK
    "COPILOT_PROVIDER_TYPE", "COPILOT_PROVIDERS_CONFIG",
    "OPENCODE_API_KEY", "OPENCODE_AUTH_CONTENT",  # opencode
)
# Extra vars hidden from one CLI only, because they matter to it but are too broad to hide from all.
AGENT_KEY_VARS = {
    # With no sign-in, opencode picks amazon-bedrock from AWS credentials and bills that account.
    "opencode": ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_BEARER_TOKEN_BEDROCK"),
}
ARG_LIMIT = 100_000  # bytes; a single argv entry is capped near 128 KB on Linux
CLAUDE_READ = "Read,Glob,Grep,WebSearch,WebFetch"
CLAUDE_WRITE = "Read,Glob,Grep,Edit,Write,Bash,WebSearch,WebFetch"
OPENCODE_READONLY = json.dumps({"edit": "deny", "bash": "deny"})


class AgentError(RuntimeError):
    pass


@dataclass
class Agent:
    name: str
    cli: str  # adapter: a key of ADAPTERS ("claude", "codex", ..., or "generic")
    bin: str | None = None  # resolved executable, None when not installed
    model: str = ""
    effort: str = ""
    instructions: str = ""
    # generic adapter only
    command: list[str] = field(default_factory=list)
    model_args: list[str] = field(default_factory=list)
    read_args: list[str] = field(default_factory=list)
    write_args: list[str] = field(default_factory=list)
    output: str = "text"  # "text" or "json:<dotted.field>"
    readonly_ok: bool = True  # False: this CLI cannot be held to read-only
    source: str = "builtin"
    install: str = ""  # how to install the CLI, e.g. "npm i -g @openai/codex"
    confidence: str = "custom"  # "verified": flags checked against the CLI's --help; "unverified"; "custom" (config)
    note: str = ""  # anything the user should know about this CLI

    @property
    def available(self) -> bool:
        return bool(self.bin)

    @property
    def sessions(self) -> bool:
        return self.cli in SESSION_CLIS

    def missing(self, short: bool = False) -> str:
        """Why this agent cannot run here, and how to fix it ("" when it is installed)."""
        if self.available:
            return ""
        if self.cli == "generic":
            exe = self.command[0] if self.command else self.name
            why = f"its command {exe!r} was not found on PATH"
        else:
            why = "its CLI is not installed on this machine" + (f" (install: {self.install})" if self.install else "")
        return why if short else f"agent {self.name!r}: {why}"

    def describe(self) -> dict:
        return {"name": self.name, "cli": self.cli, "available": self.available, "path": self.bin,
                "model": self.model or None, "effort": self.effort or None, "sessions": self.sessions,
                "read_only_enforced": self.readonly_ok, "source": self.source, "install": self.install or None,
                "confidence": self.confidence, "note": self.note or None}


class Call(NamedTuple):
    """How to run one turn: argv, text for stdin (None: prompt is in argv), output parser, env changes (None removes)."""
    cmd: list[str]
    stdin: str | None
    parse: Callable[[subprocess.CompletedProcess], dict]
    env: dict[str, str | None] = {}


# Built-in CLIs, in default roster order: executable, adapter, install hint, confidence, read-only enforced, note.
BUILTINS = {
    "claude": dict(exe="claude", install="npm i -g @anthropic-ai/claude-code", confidence="verified"),
    "codex": dict(exe="codex", install="npm i -g @openai/codex", confidence="verified"),
    "gemini": dict(exe="gemini", install="npm i -g @google/gemini-cli", confidence="verified",
                   note="Since June 2026 Gemini CLI takes Code Assist Standard/Enterprise sign-ins only; "
                        "free and Google AI Pro/Ultra accounts moved to Antigravity (agy)."),
    "qwen": dict(exe="qwen", install="npm i -g @qwen-code/qwen-code", confidence="verified"),
    "copilot": dict(exe="copilot", install="npm i -g @github/copilot", confidence="verified"),
    "opencode": dict(exe="opencode", install="npm i -g opencode-ai", confidence="verified"),
    "droid": dict(exe="droid", install="npm i -g @factory/cli", confidence="verified"),
    "goose": dict(exe="goose", install="Homebrew or the installer from github.com/aaif-goose/goose", confidence="verified",
                  note="Read-only turns run in goose's chat mode, which has no tools: it cannot read files."),
    "amp": dict(exe="amp", install="npm i -g @ampcode/cli", confidence="verified", readonly_ok=False,
                note="No read-only mode; joins --write runs only."),
    "crush": dict(exe="crush", install="npm i -g @charmland/crush", confidence="verified", readonly_ok=False,
                  note="No read-only mode and no sessions; joins --write runs only."),
    "cursor-agent": dict(exe="cursor-agent", install="curl https://cursor.com/install -fsS | bash", confidence="unverified",
                         readonly_ok=False, note="Flags not checked against a real install; joins --write runs only."),
    "agy": dict(exe="agy", install="Google Antigravity's installer", confidence="unverified", readonly_ok=False,
                note="Antigravity CLI. Flags come from docs only and --sandbox may not mean read-only; joins --write runs only."),
}


def find_cli(name: str) -> str | None:
    if os.sep in name:
        return name if os.access(name, os.X_OK) else None
    if found := shutil.which(name):
        return found
    for d in (Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        if (d / name).is_file() and os.access(d / name, os.X_OK):
            return str(d / name)
    return None


def builtin_agents() -> dict[str, Agent]:
    """One agent per known CLI, installed or not, in the default roster order."""
    out = {}
    for n, spec in BUILTINS.items():
        spec = dict(spec)
        out[n] = Agent(n, n, find_cli(spec.pop("exe")), **spec)
    return out


RESERVED_NAMES = frozenset({"all", "others"})
AGENT_NAME = re.compile(r"^[A-Za-z0-9_.\-]+$")


def check_agent_name(name: str) -> None:
    """Agent names must survive the plan grammar: `my bot` or `all` would change what a plan means."""
    if not AGENT_NAME.match(name):
        raise AgentError(f"agent {name!r}: a name may only use letters, digits, '_', '.' and '-'")
    if name in RESERVED_NAMES:
        raise AgentError(f"agent {name!r}: that name is a plan selector; pick another name")


def custom_agent(name: str, spec: dict, base: dict[str, Agent]) -> Agent:
    """An agent from the config file: a renamed built-in (`cli = "claude"`) or any command."""
    check_agent_name(name)
    spec = dict(spec)
    if "cli" in spec:
        parent = base.get(spec.pop("cli"))
        if parent is None:
            raise AgentError(f"agent {name!r}: unknown cli; use one of {', '.join(base)}")
        keep = {k: spec[k] for k in ("model", "effort", "instructions") if k in spec}
        return replace(parent, name=name, source="config", **keep)
    if not spec.get("command"):
        raise AgentError(f"agent {name!r}: needs either cli = \"<built-in>\" or command = [...]")
    allowed = ("command", "model", "effort", "instructions", "model_args", "read_args", "write_args", "output",
               "readonly_ok", "install", "note")
    if unknown := set(spec) - set(allowed):
        raise AgentError(f"agent {name!r}: unknown keys {sorted(unknown)}")
    # huddle can only hold a command to read-only through its read_args; without them it is trusted
    # only if the config says so (readonly_ok = true, e.g. for a chat-only tool that cannot edit files).
    spec.setdefault("readonly_ok", bool(spec.get("read_args")))
    return Agent(name, "generic", find_cli(spec["command"][0]), source="config", **spec)


def version(agent: Agent) -> str:
    try:
        p = subprocess.run([agent.bin, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=10)
        return (p.stdout or p.stderr).strip().splitlines()[0][:60]
    except Exception:
        return ""


def _last_json(text: str) -> dict:
    for cand in [text.strip(), *reversed(text.splitlines())]:
        cand = cand.strip()
        if cand.startswith("{") and cand.endswith("}"):
            try:
                obj = json.loads(cand)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    raise AgentError(f"no JSON in CLI output: {text.strip()[:300]}")


def _events(text: str) -> list[dict]:
    """The JSON objects in JSONL output, skipping anything that is not one."""
    out = []
    for line in text.splitlines():
        if line.lstrip().startswith("{"):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                out.append(ev)
    return out


def _stderr(p: subprocess.CompletedProcess) -> str:
    """The useful part of stderr: the first 'Error:' line if there is one (CLIs often print warnings first)."""
    err = (p.stderr or "").strip()
    for line in err.splitlines():
        if line.strip().lower().startswith(("error:", "error ")):
            return line.strip()[:400]
    return err[:400]


def _message(err) -> str:
    """Text of an error that may be a string, or an object with a message somewhere inside."""
    if isinstance(err, dict):
        data = err.get("data") if isinstance(err.get("data"), dict) else {}
        return str(err.get("message") or data.get("message") or err.get("name") or err)[:400]
    return str(err)[:400]


def _arg(prompt: str) -> str:
    """A prompt passed as an argument, kept from being read as a flag."""
    return " " + prompt if prompt.startswith("-") else prompt


def _claude(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    cmd = [a.bin, "-p", "--output-format", "json"]
    cmd += ["--model", a.model] if a.model else []
    cmd += ["--effort", a.effort] if a.effort else []
    cmd += (["--permission-mode", "acceptEdits", "--allowedTools", CLAUDE_WRITE] if write
            else ["--tools", CLAUDE_READ, "--allowedTools", CLAUDE_READ])
    cmd += ["--resume", session] if session else ([] if keep else ["--no-session-persistence"])

    def parse(p: subprocess.CompletedProcess) -> dict:
        if p.returncode != 0 and not p.stdout.strip():
            raise AgentError(f"claude exited {p.returncode}: {p.stderr.strip()[:400]}")
        data = _last_json(p.stdout)
        if data.get("is_error") or p.returncode != 0:
            raise AgentError(f"claude error: {data.get('result') or p.stderr.strip()[:400]}")
        note = f"stop_reason={data['stop_reason']}" if data.get("stop_reason") in ("max_tokens", "refusal") else ""
        return {"text": data.get("result") or "", "session": data.get("session_id"), "usage": data.get("usage") or {}, "note": note}

    return Call(cmd, prompt, parse)


def _codex(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    mode = "workspace-write" if write else "read-only"
    common = ["--json", "--skip-git-repo-check", "-c", 'web_search="live"']
    common += ["-m", a.model] if a.model else []
    common += ["-c", f'model_reasoning_effort="{a.effort}"'] if a.effort else []
    if session:  # `exec resume` has no --sandbox, so set the sandbox through config
        cmd = [a.bin, "exec", "resume", *common, "-c", f'sandbox_mode="{mode}"', session, "-"]
    else:
        cmd = [a.bin, "exec", *common, "--sandbox", mode, *([] if keep else ["--ephemeral"]), "-"]

    def parse(p: subprocess.CompletedProcess) -> dict:
        sid, texts, usage, err = None, [], {}, ""
        for ev in _events(p.stdout):
            kind, item = ev.get("type", ""), ev.get("item") or {}
            if kind == "thread.started":
                sid = ev.get("thread_id") or sid
            elif kind == "item.completed" and item.get("type") == "agent_message" and item.get("phase") != "commentary":
                texts.append(item.get("text") or "")
            elif kind == "turn.completed":
                usage = ev.get("usage") or {}
            elif kind in ("error", "turn.failed"):
                err = _message(ev.get("error") or ev.get("message") or ev)
        if (p.returncode != 0 or err) and not texts:
            raise AgentError(f"codex exited {p.returncode}: {err or _stderr(p)}")
        return {"text": texts[-1] if texts else "", "session": sid, "usage": usage, "note": ""}

    return Call(cmd, prompt, parse)


def _gemini(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # --skip-trust: headless runs in an untrusted folder fail, and force the approval mode back to default.
    cmd = [a.bin, "--skip-trust", "-o", "json", "--approval-mode", "yolo" if write else "plan"]
    cmd += ["-m", a.model] if a.model else []
    cmd += ["--resume", session] if session else []
    cmd += ["-p", _arg(prompt)]

    def parse(p: subprocess.CompletedProcess) -> dict:
        try:
            data = _last_json(p.stdout)
        except AgentError:
            data = {}
        if not data:  # fatal errors leave stdout empty and put the JSON object on stderr
            try:
                err = _message(_last_json(p.stderr).get("error"))
            except AgentError:
                err = _stderr(p)
            raise AgentError(f"gemini exited {p.returncode}: {err}")
        if data.get("error") and (p.returncode != 0 or not data.get("response")):
            raise AgentError(f"gemini error: {_message(data['error'])}")
        if p.returncode != 0 and not data.get("response"):
            raise AgentError(f"gemini exited {p.returncode}: {_stderr(p)}")
        return {"text": data.get("response") or "", "session": data.get("session_id"), "usage": data.get("stats") or {}, "note": ""}

    return Call(cmd, None, parse)


def _qwen(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    cmd = [a.bin, "-o", "json", "--approval-mode", "yolo" if write else "plan"]
    cmd += ["-m", a.model] if a.model else []
    cmd += ["--resume", session] if session else []
    cmd.append(_arg(prompt))

    def parse(p: subprocess.CompletedProcess) -> dict:
        msgs: list = []
        try:  # one JSON array of messages, written at the end
            data = json.loads(p.stdout.strip() or "[]")
            msgs = data if isinstance(data, list) else [data]
        except json.JSONDecodeError:
            msgs = _events(p.stdout)
        result = next((m for m in reversed(msgs) if isinstance(m, dict) and m.get("type") == "result"), None)
        if result is None:
            raise AgentError(f"qwen exited {p.returncode}: {_stderr(p) or p.stdout.strip()[:300]}")
        if result.get("is_error") or p.returncode != 0:
            raise AgentError(f"qwen error: {_message(result.get('error') or result.get('result') or result.get('subtype'))}")
        return {"text": result.get("result") or "", "session": result.get("session_id"), "usage": result.get("usage") or {}, "note": ""}

    return Call(cmd, None, parse)


def _copilot(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # In -p mode copilot denies any tool that would need approval; read-only also denies file edits outright.
    cmd = [a.bin, "--output-format", "json"]
    cmd += ["--model", a.model] if a.model else []
    cmd += ["--reasoning-effort", a.effort] if a.effort else []
    cmd += ["--allow-all-tools"] if write else ["--deny-tool=write"]
    cmd += [f"--resume={session}"] if session else []
    cmd += ["-p", _arg(prompt)]

    def parse(p: subprocess.CompletedProcess) -> dict:
        text, sid, usage, err, code = "", None, {}, "", None
        for ev in _events(p.stdout):
            kind, data = ev.get("type", ""), ev.get("data") if isinstance(ev.get("data"), dict) else {}
            if kind == "assistant.message" and not ev.get("agentId") and data.get("content"):
                text = data["content"]
            elif kind == "session.error":
                err = _message(data or ev)
            elif kind == "result":
                sid, code, usage = ev.get("sessionId") or sid, ev.get("exitCode"), ev.get("usage") or {}
        if p.returncode != 0 or code not in (None, 0) or (err and not text):
            raise AgentError(f"copilot exited {p.returncode if p.returncode else code}: {_stderr(p) or err}")
        return {"text": text, "session": sid, "usage": usage, "note": ""}

    return Call(cmd, None, parse)


def _opencode(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # The plan agent alone still allows bash, so read-only also denies edit and bash through OPENCODE_PERMISSION.
    cmd = [a.bin, "run", "--format", "json", "--agent", "build" if write else "plan"]
    cmd += ["-m", a.model] if a.model else []
    cmd += ["--variant", a.effort] if a.effort else []
    cmd += ["--session", session] if session else []
    cmd += ["--auto"] if write else []
    env = {"OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_PERMISSION": None if write else OPENCODE_READONLY}

    def parse(p: subprocess.CompletedProcess) -> dict:
        sid, steps, err = None, [[]], ""
        for ev in _events(p.stdout):
            sid = ev.get("sessionID") or sid
            kind, part = ev.get("type", ""), ev.get("part") or {}
            if kind == "step_start":
                steps.append([])
            elif kind == "text" and part.get("text"):
                steps[-1].append(part["text"])
            elif kind == "error":
                err = _message(ev.get("error") or ev)
        texts = next((s for s in reversed(steps) if s), [])
        if (p.returncode != 0 or err) and not texts:
            raise AgentError(f"opencode exited {p.returncode}: {err or _stderr(p)}")
        return {"text": "".join(texts), "session": sid, "usage": {}, "note": ""}

    return Call(cmd, prompt, parse, env)


def _droid(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # `droid exec` is read-only unless given --auto; low allows file edits but blocks system changes.
    cmd = [a.bin, "exec", "-o", "json"]
    cmd += ["-m", a.model] if a.model else []
    cmd += ["-r", a.effort] if a.effort else []
    cmd += ["--auto", "low"] if write else []
    cmd += ["-s", session] if session else []
    cmd.append(_arg(prompt))

    def parse(p: subprocess.CompletedProcess) -> dict:
        if p.returncode != 0 and not p.stdout.strip():
            raise AgentError(f"droid exited {p.returncode}: {_stderr(p)}")
        data = _last_json(p.stdout)
        if data.get("is_error") or p.returncode != 0:
            raise AgentError(f"droid error: {data.get('result') or data.get('error_code') or _stderr(p)}")
        return {"text": data.get("result") or "", "session": data.get("session_id"), "usage": data.get("usage") or {}, "note": ""}

    return Call(cmd, None, parse)


def _goose(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # goose has no output session id, so a named session is the handle. Read-only is chat mode: no tools at all.
    name = session or (f"aihuddle-{uuid.uuid4().hex[:12]}" if keep else None)
    cmd = [a.bin, "run", "-q", "--output-format", "json"]
    cmd += ["--model", a.model] if a.model else []
    cmd += ["--name", name, *(["--resume"] if session else [])] if name else ["--no-session"]
    cmd += ["-t", _arg(prompt)]
    env = {"GOOSE_MODE": "auto" if write else "chat"}

    def parse(p: subprocess.CompletedProcess) -> dict:
        if p.returncode != 0:
            raise AgentError(f"goose exited {p.returncode}: {_stderr(p) or p.stdout.strip()[:300]}")
        data = _last_json(p.stdout)
        last = next((m for m in reversed(data.get("messages") or []) if m.get("role") == "assistant"), {})
        text = "".join(c.get("text") or "" for c in last.get("content") or [] if c.get("type") == "text")
        meta = data.get("metadata") or {}
        return {"text": text, "session": name, "usage": {"total_tokens": meta.get("total_tokens")}, "note": ""}

    return Call(cmd, None, parse, env)


def _amp(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # amp has no read-only mode: without --dangerously-allow-all, tools that need approval are refused.
    if session:
        cmd = [a.bin, "threads", "continue", session, "--stream-json"]
    else:
        cmd = [a.bin, "--stream-json"]
        cmd += ["--model", a.model] if a.model else []
        cmd += ["--effort", a.effort] if a.effort else []
    cmd += ["--dangerously-allow-all"] if write else []
    cmd += ["-x", _arg(prompt)]

    def parse(p: subprocess.CompletedProcess) -> dict:
        evs = _events(p.stdout)
        if p.returncode != 0:
            raise AgentError(f"amp exited {p.returncode}: {_stderr(p)}")
        if not evs:  # plain-text output: the last assistant message
            return {"text": p.stdout.strip(), "session": session, "usage": {}, "note": ""}
        text, sid, usage = "", session, {}
        for ev in evs:
            sid = ev.get("session_id") or sid
            if ev.get("type") == "assistant":
                parts = [c.get("text") or "" for c in (ev.get("message") or {}).get("content") or [] if c.get("type") == "text"]
                text = "".join(parts) or text
            elif ev.get("type") == "result":
                if ev.get("is_error"):
                    raise AgentError(f"amp error: {ev.get('result') or ev.get('error')}")
                text, usage = ev.get("result") or text, ev.get("usage") or {}
        return {"text": text, "session": sid, "usage": usage, "note": ""}

    return Call(cmd, None, parse)


def _crush(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    cmd = [a.bin, "run", "-q"]
    cmd += ["-m", a.model] if a.model else []
    cmd += ["--reasoning-effort", a.effort] if a.effort else []
    cmd += ["-y"] if write else []

    def parse(p: subprocess.CompletedProcess) -> dict:
        if p.returncode != 0:
            raise AgentError(f"crush exited {p.returncode}: {_stderr(p) or p.stdout.strip()[:300]}")
        return {"text": p.stdout.strip(), "session": None, "usage": {}, "note": ""}

    return Call(cmd, prompt, parse)


def _cursor(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # Unverified: from prior knowledge of the Cursor CLI, not from a real install.
    cmd = [a.bin, "-p", "--output-format", "json"]
    cmd += ["--model", a.model] if a.model else []
    cmd += ["--force"] if write else []
    cmd.append(_arg(prompt))

    def parse(p: subprocess.CompletedProcess) -> dict:
        try:
            data = _last_json(p.stdout)
        except AgentError:
            if p.returncode == 0 and p.stdout.strip():
                return {"text": p.stdout.strip(), "session": None, "usage": {}, "note": ""}
            raise AgentError(f"cursor-agent exited {p.returncode}: {_stderr(p)}") from None
        if data.get("is_error") or p.returncode != 0:
            raise AgentError(f"cursor-agent error: {data.get('result') or _stderr(p)}")
        return {"text": data.get("result") or "", "session": None, "usage": data.get("usage") or {}, "note": ""}

    return Call(cmd, None, parse)


def _agy(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    # Unverified: from Antigravity docs snippets. Older builds print nothing when stdout is not a terminal.
    cmd = [a.bin, "--output-format", "json"]
    cmd += ["--model", a.model] if a.model else []
    cmd += ["--dangerously-skip-permissions"] if write else ["--sandbox"]
    cmd += ["--conversation", session] if session else []
    cmd.append(f"--print={prompt}")

    def parse(p: subprocess.CompletedProcess) -> dict:
        if p.returncode != 0 and not p.stdout.strip():
            raise AgentError(f"agy exited {p.returncode}: {_stderr(p)}")
        if not p.stdout.strip():
            raise AgentError("agy printed nothing (agy before 1.2.11 prints nothing when not on a terminal; update it)")
        try:
            data = _last_json(p.stdout)
        except AgentError:  # plain-text output
            if p.returncode != 0:
                raise
            return {"text": p.stdout.strip(), "session": None, "usage": {}, "note": ""}
        status = str(data.get("status") or "").upper()
        if data.get("error") or p.returncode != 0 or (status and status not in ("SUCCESS", "SUCCEEDED", "COMPLETED", "OK")):
            raise AgentError(f"agy error: {_message(data.get('error') or status or _stderr(p))}")
        return {"text": data.get("response") or "", "session": data.get("conversation_id"), "usage": data.get("usage") or {}, "note": ""}

    return Call(cmd, None, parse)


def _generic(a: Agent, prompt: str, session: str | None, keep: bool, write: bool) -> Call:
    cmd = [a.bin, *a.command[1:]]
    cmd += [x.replace("{model}", a.model) for x in a.model_args] if a.model else []
    cmd += a.write_args if write else a.read_args
    inline = any("{prompt}" in x for x in cmd)
    cmd = [x.replace("{prompt}", prompt) for x in cmd]

    def parse(p: subprocess.CompletedProcess) -> dict:
        if p.returncode != 0:
            raise AgentError(f"{a.name} exited {p.returncode}: {(p.stderr or p.stdout).strip()[:400]}")
        text = p.stdout
        if a.output.startswith("json:"):
            node = _last_json(p.stdout)
            for part in a.output[5:].split("."):
                node = node.get(part) if isinstance(node, dict) else None
            text = node if isinstance(node, str) else ""
        return {"text": text.strip(), "session": None, "usage": {}, "note": ""}

    return Call(cmd, (None if inline else prompt), parse)


ADAPTERS = {"claude": _claude, "codex": _codex, "gemini": _gemini, "qwen": _qwen, "copilot": _copilot,
            "opencode": _opencode, "droid": _droid, "goose": _goose, "amp": _amp, "crush": _crush,
            "cursor-agent": _cursor, "agy": _agy, "generic": _generic}
# Adapters that return a session id and can continue that session on a later turn.
SESSION_CLIS = frozenset({"claude", "codex", "gemini", "qwen", "copilot", "opencode", "droid", "goose", "amp", "agy"})


class AgentTimeout(AgentError):
    """A call that ran past its time limit (its processes were killed)."""


class AgentCancelled(AgentError):
    """A call stopped because huddle is shutting down (Ctrl-C or SIGTERM)."""


# Every agent process still running, so all of them (and their children) can be killed on Ctrl-C or SIGTERM.
_live: set[subprocess.Popen] = set()
_live_lock = threading.Lock()
_stopping = False
KILL_GRACE = 2.0  # seconds a process group gets after SIGTERM before SIGKILL


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _kill_trees(procs: list[subprocess.Popen]) -> None:
    """Stop processes and everything they started: each one's whole process group (each was started as a group leader).
    SIGTERM first; after a short grace, SIGKILL the groups anyway, for children that ignored SIGTERM or outlived their parent."""
    if not procs:
        return
    if os.name == "nt":
        for proc in procs:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            proc.kill()
        return
    for proc in procs:
        _signal_group(proc, signal.SIGTERM)
    end = time.monotonic() + KILL_GRACE
    for proc in procs:
        try:
            proc.wait(timeout=max(end - time.monotonic(), 0.01))
        except subprocess.TimeoutExpired:
            pass
    for proc in procs:
        _signal_group(proc, signal.SIGKILL)


def stop_all() -> None:
    """Kill every running agent process and its children, and refuse to start new ones until allow_calls()."""
    global _stopping
    with _live_lock:
        _stopping = True
        procs = list(_live)
    _kill_trees(procs)


def allow_calls() -> None:
    """Let invoke() start processes again (after stop_all)."""
    global _stopping
    with _live_lock:
        _stopping = False


def _reader(stream, chunks: list[bytes]) -> threading.Thread:
    """Read a pipe to its end in the background, keeping what was read even if the end never comes."""
    def run() -> None:
        try:
            while chunk := stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536):
                chunks.append(chunk)
        except (OSError, ValueError):
            pass
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def _writer(stream, data: bytes) -> threading.Thread:
    def run() -> None:
        try:
            stream.write(data)
        except (OSError, ValueError):  # the agent exited without reading all of it
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def _text(chunks: list[bytes]) -> str:
    """Agent output as text: always UTF-8, whatever the locale, with any invalid bytes replaced."""
    return b"".join(chunks).decode("utf-8", errors="replace")


PIPE_GRACE = 2.0  # seconds to finish reading output after the agent and its process group are gone


def _run(cmd: list[str], stdin: str | None, timeout: int, env: dict, cwd: str | None) -> subprocess.CompletedProcess:
    """Run one agent process in its own process group, which is killed whole on timeout or stop_all().

    It waits on the process, not on its output pipes: a helper the agent left running (a daemon, a dev server)
    may hold the pipes open long after the agent exits. Once the agent exits, its group is stopped and whatever
    it printed is returned. Text in and out is UTF-8 whatever the locale."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True})
    with _live_lock:
        if _stopping:
            raise AgentCancelled("cancelled")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd, **group)
        _live.add(proc)
    out: list[bytes] = []
    err: list[bytes] = []
    threads = [_reader(proc.stdout, out), _reader(proc.stderr, err)]
    if stdin is not None:
        threads.append(_writer(proc.stdin, stdin.encode("utf-8", errors="replace")))

    def drain() -> None:
        end = time.monotonic() + PIPE_GRACE
        for t in threads:
            t.join(max(end - time.monotonic(), 0.01))

    try:
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_trees([proc])
            drain()
            raise
        except BaseException:
            _kill_trees([proc])
            raise
    finally:
        with _live_lock:
            _live.discard(proc)
    if os.name != "nt" and _group_alive(proc.pid):  # it finished but left helpers running: stop them too
        _kill_trees([proc])
    drain()
    with _live_lock:
        if _stopping:
            raise AgentCancelled("cancelled")
    return subprocess.CompletedProcess(cmd, proc.returncode, _text(out), _text(err))


def invoke(agent: Agent, prompt: str, *, session: str | None = None, keep_session: bool = False, write: bool = False,
           cwd: str | None = None, timeout: int = 1800, keep_api_keys: bool = False, spill: Path | None = None) -> dict:
    """Run one headless turn. Returns {"text", "session", "usage", "note", "seconds"}."""
    if not agent.available:
        raise AgentError(agent.missing())
    hidden = () if keep_api_keys else (*API_KEY_VARS, *AGENT_KEY_VARS.get(agent.cli, ()))
    build = ADAPTERS[agent.cli]
    cmd, stdin, parse, extra = build(agent, prompt, session, keep_session, write)
    if stdin is None and len(prompt.encode()) > ARG_LIMIT:
        # This CLI takes its prompt on the command line, which has a size limit: hand it a file.
        if spill is None:
            raise AgentError(f"{agent.name}: prompt too large for a command-line argument")
        spill.parent.mkdir(parents=True, exist_ok=True)
        spill.write_text(prompt, encoding="utf-8")
        cmd, stdin, parse, extra = build(agent, f"Your full instructions are in the file {spill.resolve()}. Read all of it, then do what it says.",
                                         session, keep_session, write)
    env = {k: v for k, v in os.environ.items() if k not in hidden}
    for k, v in extra.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    t0, last = time.monotonic(), None
    for attempt in range(1 if write else 2):  # never blindly repeat a turn that may have edited files
        try:
            proc = _run(cmd, stdin, timeout, env, cwd)
            out = parse(proc)
            if not out["text"].strip():
                raise AgentError(f"{agent.name} returned no text ({out['note'] or 'no reason given'})")
            out["seconds"] = round(time.monotonic() - t0, 1)
            return out
        except subprocess.TimeoutExpired:
            raise AgentTimeout(f"{agent.name} timed out after {timeout}s and was stopped; "
                               f"give it longer with --timeout (now {timeout})") from None
        except AgentCancelled:
            raise
        except AgentError as e:
            last = e
            if attempt == 0 and not write:
                time.sleep(float(os.environ.get("AIHUDDLE_RETRY_DELAY", "5")))
    raise last
