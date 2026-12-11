"""Command line: huddle run | continue | resume | runs | show | agents | doctor | init | plans."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import stat
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import __version__
from .agents import API_KEY_VARS, AgentError, builtin_agents, invoke, stop_all, version
from .config import Config, ConfigError, global_config, load, starter
from .engine import ATTACH_LIMIT, _size, execute, gather_attachments, plan_summary
from .plan import FORMATIONS, PlanError, from_json, parse, render, to_json, wrapped
from .store import RunError, RunStore, all_runs, find_run, load_calls, run_summary, runs_home

COMMANDS = ("run", "continue", "resume", "runs", "show", "agents", "doctor", "init", "plans")
PROBE_PROMPT = "Reply with the word OK"


def err(msg: str) -> int:
    print(f"huddle: {msg}", file=sys.stderr)
    return 1


def warn(msg: str) -> None:
    print(f"huddle: warning: {msg}", file=sys.stderr)


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else many or word + 's'}"


def pick_roster(cfg: Config, wanted: str | None, write: bool) -> list[str]:
    """The agents for this run, in order: --agents, else the config roster, else everything installed.

    -a is taken as given, so a problem with it is an error. Agents in the config roster that cannot run here
    (not installed, or write-only in a read-only run) are skipped with a warning."""
    if wanted:
        names = [n.strip() for n in wanted.split(",") if n.strip()]
        for n in names:
            if n not in cfg.agents:
                raise PlanError(f"unknown agent {n!r}; known: {', '.join(cfg.agents)}")
            if not cfg.agents[n].available:
                raise PlanError(f"{cfg.agents[n].missing()}; install it or leave it out of -a")
            if not cfg.agents[n].readonly_ok and not write:
                raise PlanError(f"agent {n!r} cannot be held to read-only, so it only joins runs started with --write")
        return list(dict.fromkeys(names))
    if cfg.roster:
        src = cfg.sources.get("roster", "your config")
        names = []
        for n in dict.fromkeys(cfg.roster):
            if n not in cfg.agents:
                raise PlanError(f"roster in {src}: unknown agent {n!r}; known: {', '.join(cfg.agents)}")
            ag = cfg.agents[n]
            if not ag.available:
                warn(f"roster in {src}: skipping {n}: {ag.missing(short=True)}")
            elif not ag.readonly_ok and not write:
                warn(f"roster in {src}: skipping {n} (it cannot be held to read-only, so it only joins --write runs)")
            else:
                names.append(n)
        if not names:
            raise PlanError(f"no agent in the roster in {src} can run here; install one, fix the roster, or pass -a")
        return names
    found = [n for n, a in cfg.agents.items() if a.available and (a.readonly_ok or write)]
    if not found:
        raise PlanError("no agent CLI found on this machine; run `huddle doctor` to see what huddle looks for")
    return found


def read_task_file(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise PlanError(f"cannot read task file {path}: no such file") from None
    except (OSError, UnicodeDecodeError) as e:
        raise PlanError(f"cannot read task file {path}: {getattr(e, 'strerror', None) or e}") from None


STDIN_WAIT = 1.0  # seconds before huddle says it is waiting for piped input


def read_stdin(needed: bool) -> str:
    """Text piped or redirected into huddle, or "" when stdin is a terminal or nothing (e.g. /dev/null).

    With a task already given (`needed` false), only a pipe or a redirected file is read: other kinds of stdin
    that a parent process leaves open (a socket from an IDE or agent harness) are not waited on."""
    stream = sys.stdin
    if stream is None or stream.isatty():
        return ""
    try:
        mode = os.fstat(stream.fileno()).st_mode
    except (OSError, ValueError):
        mode = 0
    if not needed and not (stat.S_ISFIFO(mode) or stat.S_ISREG(mode)):
        return ""
    if os.name == "posix" and not stat.S_ISREG(mode):
        import select
        ready, _, _ = select.select([stream], [], [], STDIN_WAIT)
        if not ready:  # an open pipe with nothing in it yet: say so rather than hang in silence
            print("huddle: reading input from stdin until it closes (add </dev/null to skip it)", file=sys.stderr, flush=True)
    data = stream.buffer.read() if hasattr(stream, "buffer") else stream.read().encode()
    return data.decode("utf-8", errors="replace").strip()


def with_input(text: str, piped: str) -> str:
    """The task (or follow-up) with any piped input added below it."""
    return f"{text}\n\nINPUT (from stdin):\n{piped}" if text and piped else text or piped


def size(text: str) -> int:
    """A size in bytes from e.g. 200000, 200KB, 200K or 1MB."""
    t = text.strip().upper().removesuffix("B")
    mult = {"K": 1024, "M": 1024 * 1024}.get(t[-1:], 1)
    try:
        n = int(float(t[:-1] if mult > 1 else t) * mult)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a size: {text!r} (try 200KB or 1MB)") from None
    if n < 1:
        raise argparse.ArgumentTypeError("the attach limit must be more than 0")
    return n


def add_run_options(p: argparse.ArgumentParser, follow_up: bool = False) -> None:
    if follow_up:
        p.add_argument("-p", "--plan", help="plan string or formation name (default: solo)")
        p.add_argument("-a", "--agents", help="comma-separated agents to use, in order (default: the earlier run's lead)")
    else:
        p.add_argument("-p", "--plan", help='plan string, e.g. "claude > codex+gemini > claude", or a formation name '
                                            "(default: default_plan from config, else panel with 2+ agents, else solo)")
        p.add_argument("-a", "--agents", help="comma-separated agents to use, in order (default: the roster from config, "
                                              "else every installed agent that can run read-only)")
    p.add_argument("--write", action="store_true", help="let build/fix roles edit files (everything else stays read-only)")
    p.add_argument("-C", "--cwd", default=None if follow_up else ".",
                   help="directory the agents work in (default: " + ("the earlier run's directory)" if follow_up else "here)"))
    p.add_argument("--config", help="config file (default: ~/.config/aihuddle/config.toml, then ./huddle.toml)")
    p.add_argument("--json", action="store_true", help="print one JSON object on stdout instead of the answer")
    p.add_argument("--dry-run", action="store_true", help="show the resolved plan and stop")
    p.add_argument("--timeout", type=int, default=1800, help="seconds allowed per agent call (default 1800)")
    p.add_argument("--workers", type=int, default=8, help="most calls to run at once (default 8)")
    p.add_argument("--out-dir", help="where runs are saved (default ~/.aihuddle, or $AIHUDDLE_HOME)")
    p.add_argument("--keep-api-keys", action="store_true",
                   help="pass provider API keys through to the CLIs (default: hide them so CLIs use their own sign-in)")
    p.add_argument("--attach", action="append", default=[], metavar="PATH",
                   help="add a file's text to the task, or every text file under a directory (repeatable)")
    p.add_argument("--attach-limit", type=size, default=ATTACH_LIMIT, metavar="SIZE",
                   help="most text to attach, all files together (default 200KB)")
    p.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr (errors still print)")


def build_parser(prog: str = "huddle") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description="Huddle the AI agent CLIs on your machine (on your own subscriptions), in any order, on one task.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a plan on a task (the default command)")
    r.add_argument("task", nargs="*", help="the task (or -f FILE, or stdin)")
    r.add_argument("-f", "--file", help="read the task from a file")
    add_run_options(r)
    s = sub.add_parser("resume", help="finish an interrupted or failed run")
    s.add_argument("run", nargs="?", default=None, help="run id, prefix or path (default: the newest unfinished run)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--config")
    s.add_argument("--out-dir")
    s.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr (errors still print)")
    c = sub.add_parser("continue", help="ask a follow-up on a past run (a new run that carries the old answer)")
    c.add_argument("args", nargs="*", metavar="[RUN] FOLLOW-UP",
                   help="optional run (a run id like 20261211-1803..., or a run directory; default: latest finished "
                        "run), then the follow-up")
    c.add_argument("-f", "--file", help="read the follow-up from a file")
    add_run_options(c, follow_up=True)
    rs = sub.add_parser("runs", help="list past runs, newest first")
    rs.add_argument("--limit", type=int, default=20, help="show at most N runs (default 20, 0 for all)")
    rs.add_argument("--json", action="store_true")
    rs.add_argument("--out-dir")
    sh = sub.add_parser("show", help="print a past run's answer again")
    sh.add_argument("run", nargs="?", help="run id, prefix or path (default: latest finished run)")
    sh.add_argument("--calls", action="store_true", help="print every call, not just the answer")
    sh.add_argument("--json", action="store_true")
    sh.add_argument("--out-dir")
    a = sub.add_parser("agents", help="list the agent CLIs found on this machine")
    a.add_argument("--json", action="store_true")
    a.add_argument("--config")
    a.add_argument("-C", "--cwd", default=".")
    d = sub.add_parser("doctor", help="check which agent CLIs are installed, signed in and working")
    d.add_argument("names", nargs="*", metavar="AGENT", help="only check these agents")
    d.add_argument("--probe", action="store_true", help=f"send each ready agent a tiny prompt ({PROBE_PROMPT!r}) to check it works")
    d.add_argument("--timeout", type=int, default=90, help="seconds allowed per probe (default 90)")
    d.add_argument("--keep-api-keys", action="store_true", help="probe with provider API keys passed through")
    d.add_argument("--json", action="store_true")
    d.add_argument("--config")
    d.add_argument("-C", "--cwd", default=".")
    i = sub.add_parser("init", help="write a starter config listing the agents found here")
    i.add_argument("--global", dest="glob", action="store_true", help=f"write {global_config()} instead of ./huddle.toml")
    i.add_argument("--force", action="store_true", help="overwrite an existing file")
    i.add_argument("-C", "--cwd", default=".", help="directory to write huddle.toml in (default: here)")
    pl = sub.add_parser("plans", help="list formations and roles")
    pl.add_argument("--json", action="store_true")
    pl.add_argument("--config")
    pl.add_argument("-C", "--cwd", default=".")
    return p


def cmd_agents(a) -> int:
    cfg = load(a.config, a.cwd)
    rows = [{**ag.describe(), "version": version(ag) if ag.available else None} for ag in cfg.agents.values()]
    if a.json:
        print(json.dumps({"agents": rows}, indent=2))
        return 0
    for r in rows:
        if r["available"]:
            extra = ", ".join(x for x in (r["model"], "keeps a session" if r["sessions"] else "",
                                          "" if r["read_only_enforced"] else "only with --write") if x)
            print(f"  ready    {r['name']:<14} {r['version'] or '':<28} {extra}".rstrip())
        else:
            print(f"  missing  {r['name']}")
    return 0


def cmd_doctor(a) -> int:
    cfg = load(a.config, a.cwd)
    if unknown := [n for n in a.names if n not in cfg.agents]:
        return err(f"unknown agent {', '.join(unknown)}; known: {', '.join(cfg.agents)}")
    agents = [cfg.agents[n] for n in (a.names or cfg.agents)]
    ready = [ag for ag in agents if ag.available]
    with ThreadPoolExecutor(max_workers=8) as pool:
        versions = dict(zip((ag.name for ag in ready), pool.map(version, ready)))
    probes: dict[str, dict] = {}
    if a.probe and ready:
        if not a.json:
            print(f"Probing {plural(len(ready), 'agent')} with {PROBE_PROMPT!r} (up to {a.timeout}s each)...", file=sys.stderr, flush=True)
        probes = probe(ready, a.timeout, a.keep_api_keys)
    rows = []
    for ag in agents:
        row = {**ag.describe(), "version": versions.get(ag.name), "install": getattr(ag, "install", "") or ""}
        if ag.available:
            row["status"] = "ready"
            if ag.name in probes:
                row["probe"] = probes[ag.name]
                row["status"] = "working" if probes[ag.name]["ok"] else "not working"
        else:
            row["status"] = "missing"
        rows.append(row)
    keys = [k for k in API_KEY_VARS if os.environ.get(k)]
    good = [r for r in rows if r["status"] == ("working" if a.probe else "ready")]
    src = cfg.sources.get("roster", "your config")
    roster_issues = [f"roster in {src} lists {n}, which is not defined" if n not in cfg.agents else
                     f"roster in {src} lists {n}, which is not installed; runs skip it"
                     + (f" (install: {cfg.agents[n].install})" if cfg.agents[n].install else "")
                     for n in cfg.roster if n not in cfg.agents or not cfg.agents[n].available]
    if a.json:
        print(json.dumps({"ok": bool(good), "agents": rows, "api_keys_set": keys, "probed": a.probe,
                          "roster": cfg.roster, "roster_problems": roster_issues, "config_warnings": cfg.warnings}, indent=2))
        return 0 if good else 1
    for r in rows:
        if r["status"] == "missing":
            how = f"install: {r['install']}" if r["install"] else "not installed"
            print(f"  missing      {r['name']:<14} {how}")
            continue
        extra = "" if r["read_only_enforced"] else "  (only joins --write runs)"
        print(f"  {r['status']:<12} {r['name']:<14} {r['version'] or '':<30}{extra}".rstrip())
        if pr := r.get("probe"):
            print(f"               {'replied' if pr['ok'] else 'error'} in {pr['seconds']}s: {pr['reply'] if pr['ok'] else pr['error']}")
    if keys:
        print(f"\nNote: {', '.join(keys)} {'is' if len(keys) == 1 else 'are'} set. huddle hides provider API keys from the agents"
              " so each CLI uses its own sign-in (your subscription). Pass --keep-api-keys to bill the key instead.")
    for msg in cfg.warnings + roster_issues:
        print(f"\nWarning: {msg}")
    total = len(rows)
    if a.probe:
        print(f"\n{len(good)} of {plural(total, 'agent')} working.", end="")
        if bad := [r["name"] for r in rows if r["status"] == "not working"]:
            print(f" Not working: {', '.join(bad)}. Run that CLI once by hand to sign in, then try again.", end="")
        print()
    else:
        print(f"\n{len(good)} of {plural(total, 'agent')} installed." + (" Run `huddle doctor --probe` to check each one is signed in." if good else ""))
    if not good and not a.probe:
        print("Install one of the agent CLIs above and sign in to it, then run `huddle doctor` again.")
    return 0 if good else 1


def probe(agents: list, timeout: int, keep_api_keys: bool) -> dict[str, dict]:
    """Send every agent a tiny read-only prompt at once, in an empty directory."""
    def one(ag) -> dict:
        t0 = time.monotonic()
        try:
            out = invoke(ag, PROBE_PROMPT, cwd=scratch, timeout=timeout, keep_api_keys=keep_api_keys)
        except Exception as e:  # report every failure, whatever its kind
            return {"ok": False, "seconds": round(time.monotonic() - t0, 1), "error": str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__}
        reply = " ".join(out["text"].split())[:80]
        return {"ok": True, "seconds": out["seconds"], "reply": reply, "said_ok": "OK" in out["text"].upper()}

    with tempfile.TemporaryDirectory(prefix="huddle-probe-") as scratch:
        with ThreadPoolExecutor(max_workers=len(agents)) as pool:
            return dict(zip((ag.name for ag in agents), pool.map(one, agents)))


def cmd_init(a) -> int:
    target = global_config() if a.glob else Path(a.cwd) / "huddle.toml"
    if target.exists() and not a.force:
        return err(f"{target} already exists; add --force to overwrite it")
    agents = builtin_agents()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(starter(agents), encoding="utf-8")
    found = [n for n, ag in agents.items() if ag.available and ag.readonly_ok]
    print(f"Wrote {target}")
    print(f"Roster: {', '.join(found)}" if found else "No agent CLIs found yet; run `huddle doctor` to see how to install one.")
    return 0


def cmd_runs(a) -> int:
    runs = all_runs(runs_home(a.out_dir))
    rows = [run_summary(d) for d in (runs[:a.limit] if a.limit > 0 else runs)]
    if a.json:
        print(json.dumps({"runs": rows, "total": len(runs)}, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print(f"No runs yet under {runs_home(a.out_dir)}.")
        return 0
    for r in rows:
        task = f"follow-up: {r['follow_up']}" if r.get("follow_up") else r["task"]
        task = task if len(task) <= 60 else task[:57] + "..."
        status = "done (early)" if r["status"] == "done" and r.get("stopped_early") else r["status"]
        print(f"{r['id']:<24} {r['when'].replace('T', ' ')[:16]:<16}  {status:<12}  {short_plan(r['plan']):<40}  {task}")
    if len(runs) > len(rows):
        print(f"({plural(len(runs) - len(rows), 'older run')} not shown; use --limit 0 to see all)")
    return 0


def short_plan(plan: str, width: int = 40) -> str:
    """A plan cut to fit a column, at a step boundary rather than mid-word."""
    if len(plan) <= width:
        return plan
    kept = ""
    for step in plan.split(" > "):
        nxt = f"{kept} > {step}" if kept else step
        if len(nxt) + len(" > ...") > width:
            break
        kept = nxt
    return f"{kept} > ..." if kept else plan[:width - 3] + "..."


def print_answer(res: dict) -> None:
    many = len(res["finals"]) > 1
    print("\n\n".join((f"## {f['agent']}\n\n" if many else "") + f["text"] for f in res["finals"]))
    for n in res["notes"]:
        print(f"\n---\n{n['role']} ({n['agent']}):\n\n{n['text']}")


def read_report(run_dir: Path) -> dict | None:
    path = run_dir / "report.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def cmd_show(a) -> int:
    run_dir = find_run(runs_home(a.out_dir), a.run, finished=True)
    info, res = run_summary(run_dir), read_report(run_dir)
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    calls = res["calls"] if res else load_calls(run_dir)
    if a.json:
        print(json.dumps({**info, "task": meta.get("task", ""), "finals": res["finals"] if res else [],
                          "notes": res["notes"] if res else [], "errors": res["errors"] if res else [],
                          "calls": calls}, indent=2, ensure_ascii=False))
        return 0
    print(f"run:    {run_dir}\nplan:   {info['plan']}\nstatus: {info['status']}", file=sys.stderr)
    if a.calls:
        print("\n\n".join(f"### {c['tag']} ({c['agent']}, {c['role']})\n\n{c['text']}" for c in calls))
        return 0
    if not res:
        return err(f"run {run_dir.name} has not finished ({info['status']}). `huddle resume {run_dir}` finishes it; "
                   "--calls shows the calls saved so far")
    print_answer(res)
    return 0


RUN_ID = re.compile(r"^\d{8}-")  # a run id, or a prefix of one that includes the date and a dash


def run_ref(home: Path, word: str) -> bool:
    """Whether the first word of `huddle continue` names a run rather than starting the follow-up.

    Only a run directory, an exact run id, or something shaped like a run id (20261211-1803...) counts,
    so a follow-up such as "2 more tests" is never mistaken for a run."""
    path = Path(word).expanduser()
    return (path / "run.json").is_file() or (home / word / "run.json").is_file() or bool(RUN_ID.match(word))


def cmd_continue(a) -> int:
    home, words, prev_ref = runs_home(a.out_dir), list(a.args), None
    if words and run_ref(home, words[0]):
        prev_ref = words.pop(0)  # find_run below says so if it matches no run, or several
    prev = find_run(home, prev_ref, finished=True)
    follow = read_task_file(a.file) if a.file else " ".join(words).strip()
    follow = with_input(follow, read_stdin(needed=not follow))
    if not follow:
        if prev_ref:
            return err(f"no follow-up given for run {prev.name}; e.g. huddle continue {prev_ref} \"now write the tests for it\"")
        return err("no follow-up given; e.g. huddle continue \"now write the tests for it\"")
    res = read_report(prev)
    if not res or not res.get("finals"):
        return err(f"run {prev.name} has no final answer to continue from; `huddle resume {prev}` finishes it")
    meta = json.loads((prev / "run.json").read_text(encoding="utf-8"))
    answers = "\n\n".join(f"EARLIER FINAL ANSWER ({f['agent']}):\n{f['text']}" for f in res["finals"])
    task = (f"This continues an earlier task. The earlier task and its final answer are below for context; "
            f"what to do now is the FOLLOW-UP.\n\nEARLIER TASK:\n{meta.get('task', '')}\n\n{answers}\n\nFOLLOW-UP:\n{follow}")
    if not a.plan:
        a.plan = "solo"
        a.agents = a.agents or (meta.get("roster") or [None])[0]
    a.cwd = a.cwd or (meta.get("cwd") if meta.get("cwd") and Path(meta["cwd"]).is_dir() else ".")
    a.config = a.config or meta.get("config")
    earlier = " ".join((meta.get("follow_up") or meta.get("task") or "").split())
    excerpt = earlier if len(earlier) <= 60 else earlier[:57] + "..."
    started = start(a, task, {"continues": str(prev), "continues_summary": f"{prev.name} ({excerpt})", "follow_up": follow})
    return started if isinstance(started, int) else finish(*started, a.json, a.quiet)


def getting_started() -> int:
    try:
        agents = load(None, ".").agents
    except Exception:  # a broken config must not hide the welcome text
        agents = builtin_agents()
    found = [n for n, ag in agents.items() if ag.available and ag.readonly_ok]
    print("huddle runs the AI coding agents on your machine together, on your own sign-ins.\n")
    if found:
        print(f"Agents found: {', '.join(found)}   (details: huddle doctor)\n")
    else:
        print("No agent CLIs found yet. `huddle doctor` shows what huddle looks for and how to install each one.\n")
    lead, rest = (found[0], found[1:]) if found else ("claude", ["codex", "gemini"])
    plan = f"{lead} > {' + '.join(f'{n}:attack' for n in rest[:2])} > {lead}:rewrite" if rest else f"{lead} > {lead}:attack > {lead}:rewrite"
    print("Try:")
    print('  huddle "What does this repo do, and where would you start reading?"')
    print(f'  huddle "Find the riskiest bug in src/" -p "{plan}"')
    print('  huddle continue "Now write a test that proves it"')
    print("\nMore: huddle --help, huddle plans, huddle init (starter config), huddle runs (past runs)")
    return 0


def cmd_plans(a) -> int:
    cfg = load(a.config, a.cwd)
    if a.json:
        print(json.dumps({"formations": {k: v[0] for k, v in FORMATIONS.items()}, "plans": cfg.plans,
                          "roles": {n: {"kind": r.kind, "writes": r.writes} for n, r in cfg.roles.items()}}, indent=2))
        return 0
    print("Formations (use with -p NAME):")
    for name, (text, what) in FORMATIONS.items():
        print(f"  {name:<9} {text}\n            {what}")
    for name, text in cfg.plans.items():
        print(f"  {name:<9} {text}\n            (from your config)")
    print("\nRoles (agent:role):\n  " + ", ".join(cfg.roles))
    print("\nSelectors: all, others (everyone but the first), @1 @2 @3 (position in the roster, wrapping)")
    return 0


def check_write_only(steps: list, cfg: Config) -> None:
    """An agent that cannot be held to read-only may only take roles that write, even in a --write run."""
    for step in steps:
        for m in step:
            if not cfg.agents[m.agent].readonly_ok and not cfg.roles[m.role].writes:
                raise PlanError(f"agent {m.agent!r} cannot be held to read-only, so it can only take build/fix roles "
                                f"(roles that write); give {m.role} to another agent")


def start(a, task: str, extra: dict | None = None) -> tuple[Config, RunStore, list] | int:
    cwd = str(Path(a.cwd).resolve())
    if not Path(cwd).is_dir():
        return err(f"not a directory: {a.cwd}")
    cfg = load(a.config, cwd)
    for msg in cfg.warnings:
        warn(msg)
    roster = pick_roster(cfg, a.agents, a.write)
    plan_text = a.plan or cfg.default_plan or ("panel" if len(roster) > 1 else "solo")
    write_only = frozenset(n for n in roster if not cfg.agents[n].readonly_ok)
    try:
        steps = parse(plan_text, roster, cfg.roles, cfg.plans, write_only=write_only)
    except PlanError as e:
        if a.plan or not cfg.default_plan:
            raise
        raise PlanError(f"default_plan {cfg.default_plan!r} in {cfg.sources.get('default_plan', 'your config')}: {e}") from None
    used = list(dict.fromkeys(m.agent for step in steps for m in step))
    if not a.write and (writers := sorted({m.role for step in steps for m in step if cfg.roles[m.role].writes})):
        raise PlanError(f"role {'/'.join(writers)} edits files; add --write to allow that")
    check_write_only(steps, cfg)
    if a.timeout < 1 or a.workers < 1:
        raise PlanError("--timeout and --workers must be at least 1")
    attachments, attached, skipped = gather_attachments(a.attach, a.attach_limit, cwd) if a.attach else ("", [], [])
    if skipped:
        warn(f"{plural(len(skipped), 'attached item')} skipped or cut:\n" + "\n".join(f"  {x}" for x in skipped))
    if a.attach and not attached:
        raise PlanError("--attach: none of the attached paths had any text to include")
    meta = {"task": task, "plan": render(steps), "steps": to_json(steps), "roster": used, "write": a.write, "cwd": cwd,
            "config": str(Path(a.config).resolve()) if a.config else None,
            "today": datetime.now().strftime("%Y-%m-%d"), "started": datetime.now().isoformat(timespec="seconds"),
            "timeout": a.timeout, "workers": a.workers, "keep_api_keys": a.keep_api_keys,
            **({"attachments": attachments, "attached": attached, "attach_skipped": skipped} if attachments else {}), **(extra or {})}
    if a.dry_run:
        summary = plan_summary(steps, cfg.agents, cfg.roles)
        calls = f"{summary['calls']}" + (" plus one per lead" if summary["plus_one_per_lead"] else "")
        if summary["calls_if_passed"] is not None:
            calls += f" ({summary['calls_if_passed']} if every attacker replies PASS)"
        notes = []
        if wraps := wrapped(plan_text, roster, cfg.plans):
            notes.append(f"the roster has {plural(len(roster), 'agent')} ({', '.join(roster)}), so {', '.join(wraps)} "
                         f"{'wraps' if len(wraps) == 1 else 'wrap'} back to an earlier agent, which then reviews its own work")
        if a.json:
            print(json.dumps({"plan": meta["plan"], "agents": used, "steps": [[str(m) for m in s] for s in steps],
                              "cwd": cwd, "write": a.write, **summary, "notes": notes,
                              "continues": meta.get("continues"), "attached": attached, "attach_skipped": skipped}, indent=2))
        else:
            if meta.get("continues_summary"):
                print(f"continues: {meta['continues_summary']}")
            print(f"plan:   {meta['plan']}\nagents: {', '.join(used)}\ncalls:  {calls}\ncwd:    {cwd}\n"
                  f"access: {'build/fix roles may edit files' if a.write else 'read-only'}")
            for line in summary["sessions"]:
                print(f"session: {line}")
            if attached:
                print(f"attach: {plural(len(attached), 'file')}, {_size(len(attachments.encode()))}: {', '.join(attached)}")
            for n in notes:
                print(f"note:   {n}")
        return 0
    run_dir = runs_home(a.out_dir) / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    return cfg, RunStore(run_dir, meta), steps


def _interrupt(*_) -> None:
    raise KeyboardInterrupt


def finish(cfg: Config, store: RunStore, steps: list, as_json: bool, quiet: bool = False) -> int:
    meta, t0 = store.meta, time.monotonic()
    if not quiet:
        cont = f"\ncontinues: {meta['continues_summary']}" if meta.get("continues_summary") else ""
        print(f"huddle: {meta['plan']}\nrun:    {store.run_dir}{cont}", file=sys.stderr)
    for name in ("SIGTERM", "SIGHUP"):  # stop like Ctrl-C: kill the agents, save, print the resume hint
        try:
            signal.signal(getattr(signal, name), _interrupt)
        except (AttributeError, ValueError):
            pass
    try:
        res = execute(meta, store, cfg.agents, cfg.roles, steps, quiet=quiet)
    except (KeyboardInterrupt, RuntimeError) as e:
        if isinstance(e, KeyboardInterrupt):  # a second Ctrl-C must not cut the clean-up short
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                try:
                    signal.signal(getattr(signal, name), signal.SIG_IGN)
                except (AttributeError, ValueError):
                    pass
        stop_all()
        why = "interrupted" if isinstance(e, KeyboardInterrupt) else str(e)
        store.mark_stopped(why, interrupted=isinstance(e, KeyboardInterrupt))
        print(f"\nhuddle: stopped ({why}); {plural(len(store.done), 'call')} saved.\nresume: huddle resume {store.run_dir}", file=sys.stderr)
        if as_json:
            print(json.dumps({"ok": False, "error": why, "run_dir": str(store.run_dir), "plan": meta["plan"]}))
        return 130 if isinstance(e, KeyboardInterrupt) else 1
    res["seconds"] = round(time.monotonic() - t0, 1)
    report = store.save_report(res)
    if as_json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print_answer(res)
    failed = f", {len(res['errors'])} failed" if res["errors"] else ""
    if not quiet or res["errors"] or not res["ok"]:
        print(f"\nhuddle: done in {res['seconds']}s, {plural(len(res['calls']), 'call')}{failed}. report: {report}", file=sys.stderr)
    return 0 if res["ok"] else 1


def cmd_run(a) -> int:
    task = read_task_file(a.file) if a.file else " ".join(a.task).strip()
    task = with_input(task, read_stdin(needed=not task))  # piped input is added to a task argument, or is the task
    if not task:
        return err("no task given; pass it as an argument, with -f FILE, or on stdin")
    started = start(a, task)
    return started if isinstance(started, int) else finish(*started, a.json, a.quiet)


def cmd_resume(a) -> int:
    home = runs_home(a.out_dir)
    if a.run in (None, "", "latest"):
        runs = all_runs(home)
        if not runs:
            return err(f"no runs saved under {home}")
        unfinished = [d for d in runs if not (d / "report.json").is_file()]
        if not unfinished:
            print(f"huddle: nothing to resume: every run under {home} finished (`huddle show` prints the latest)",
                  file=sys.stderr)
            return 0
        run_dir = unfinished[0]
    else:
        run_dir = find_run(home, a.run)
    store = RunStore.open(run_dir)
    cfg = load(a.config or store.meta.get("config"), store.meta["cwd"])
    if store.meta.get("steps"):  # the steps exactly as resolved when the run started
        steps = from_json(store.meta["steps"])
    else:  # a run saved by an older huddle
        steps = parse(store.meta["plan"], store.meta["roster"], cfg.roles, cfg.plans)
    if missing := sorted({m.agent for step in steps for m in step if m.agent not in cfg.agents}
                         | {m.role for step in steps for m in step if m.role not in cfg.roles}):
        return err(f"run {run_dir.name} uses {', '.join(missing)}, which the config no longer defines")
    return finish(cfg, store, steps, a.json, a.quiet)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return getting_started()
    if argv[0] not in COMMANDS and argv[0] not in ("-h", "--help", "--version"):
        argv.insert(0, "run")  # `huddle "task"` means `huddle run "task"`; `huddle run -- doctor` runs the task "doctor"
    name = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    a = build_parser("aihuddle" if name.startswith("aihuddle") else "huddle").parse_args(argv)
    commands = {"run": cmd_run, "continue": cmd_continue, "resume": cmd_resume, "runs": cmd_runs, "show": cmd_show,
                "agents": cmd_agents, "doctor": cmd_doctor, "init": cmd_init, "plans": cmd_plans}
    try:
        return commands[a.cmd](a)
    except (PlanError, AgentError, ConfigError, FileNotFoundError, RunError) as e:
        return err(str(e))


def entry() -> None:
    rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    if rc == 130:
        os._exit(130)  # do not wait for agent subprocess threads after Ctrl-C
    raise SystemExit(rc)
