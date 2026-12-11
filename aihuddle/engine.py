"""Run a plan: step by step, the members of a step in parallel, each call saved as it finishes."""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .agents import Agent, AgentTimeout, allow_calls, invoke, stop_all
from .plan import PREAMBLE, SOLO_PREAMBLE, Member, Role, parse_leads
from .store import RunStore


@dataclass
class Job:
    tag: str
    step: int
    agent: Agent
    role: Role
    lead: dict | None = None


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# Directories never worth attaching: version control, dependencies, caches, virtualenvs, build output.
JUNK_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
                       ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", ".next", ".gradle",
                       "target", ".idea", ".eggs"})
JUNK_FILES = frozenset({".DS_Store", "Thumbs.db"})
JUNK_SUFFIXES = (".pyc", ".pyo", ".egg-info")
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")  # with .env files, never swept up from a directory


def _secret(name: str) -> bool:
    return name == ".env" or name.startswith(".env.") or name.endswith(SECRET_SUFFIXES) or name.startswith("id_rsa")


def _size(n: int) -> str:
    return f"{n // 1024} KB" if n >= 1024 else f"{n} bytes"
ATTACH_LIMIT = 200 * 1024  # bytes of attached text, all files together


def _shown(path: Path, base: Path | None = None) -> str:
    """A path relative to `base` (default: here) when it is under it, else absolute."""
    try:
        return path.resolve().relative_to((base or Path.cwd()).resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _attach_candidates(paths: list[str], skipped: list[str]) -> list[Path]:
    """Every file named, or found under a directory named, minus junk and likely secrets. A missing path is an error."""
    files: list[Path] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for root, dirs, names in os.walk(p):
                for d in sorted(dirs):
                    if d in JUNK_DIRS or d.endswith(JUNK_SUFFIXES):
                        skipped.append(f"{_shown(Path(root) / d)}/ (junk directory)")
                dirs[:] = sorted(d for d in dirs if d not in JUNK_DIRS and not d.endswith(JUNK_SUFFIXES))
                for n in sorted(names):
                    if _secret(n):
                        skipped.append(f"{_shown(Path(root) / n)} (may hold secrets; attach it by name to include it)")
                    elif n not in JUNK_FILES and not n.endswith(JUNK_SUFFIXES):
                        files.append(Path(root) / n)
        else:
            raise FileNotFoundError(f"--attach: no such file or directory: {raw}")
    seen, unique = set(), []
    for f in files:
        if (key := f.resolve()) not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def gather_attachments(paths: list[str], limit: int = ATTACH_LIMIT, workdir: str | None = None) -> tuple[str, list[str], list[str]]:
    """Read the attached files into one ATTACHED FILES section for the task.

    Returns (section text, files included, things skipped or cut). Binary files and junk directories are skipped;
    once `limit` bytes of text are in, the file that crosses it is cut and later files are skipped. In the
    section, each path is relative to `workdir` (the agents' working directory) when under it, else absolute."""
    skipped: list[str] = []
    files = _attach_candidates(paths, skipped)
    base = Path(workdir) if workdir else None
    parts, included, used = [], [], 0
    for f in files:
        name = _shown(f)
        try:
            data = f.read_bytes()
        except OSError as e:
            skipped.append(f"{name} (unreadable: {e.strerror or e})")
            continue
        if b"\0" in data[:8192]:
            skipped.append(f"{name} (binary)")
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            skipped.append(f"{name} (binary or not UTF-8)")
            continue
        room = limit - used
        if room <= 0:
            skipped.append(f"{name} (over the {_size(limit)} attach limit)")
            continue
        body, cut = text, ""
        if len(data) > room:
            body = data[:room].decode("utf-8", errors="ignore")
            kept = len(body.encode())
            skipped.append(f"{name} (cut to {kept} of {len(data)} bytes by the {_size(limit)} attach limit)")
            cut = f"[cut here: only the first {kept} of {len(data)} bytes fit the attach limit]\n"
        used += len(body.encode())
        if body and not body.endswith("\n"):
            body += "\n"
        included.append(name)
        parts.append(f'<file path="{_shown(f, base)}">\n{body}{cut}</file>')
    if not parts:
        return "", included, skipped
    head = (f"ATTACHED FILES ({len(parts)} file{'s' if len(parts) != 1 else ''} the user attached to this task; "
            "each file's path is in its <file> tag, relative to your working directory when it is inside it):")
    return head + "\n\n" + "\n\n".join(parts), included, skipped


def _ago(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


class Progress:
    """Which calls are still running, on stderr: one updating line on a terminal, else an occasional plain line."""

    def __init__(self, log, quiet: bool = False, stream=None):
        self.stream = stream or sys.stderr
        self.quiet = quiet
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.every = 1.0 if self.tty else float(os.environ.get("AIHUDDLE_PROGRESS_EVERY", "30"))
        self._log, self._shown, self._last = log, False, 0.0

    def clear(self) -> None:
        if self._shown:
            self.stream.write("\r\033[K")
            self.stream.flush()
            self._shown = False

    def log(self, msg: str) -> None:
        self.clear()
        self._log(msg)

    def info(self, msg: str) -> None:
        """A routine line, which --quiet hides."""
        if not self.quiet:
            self.log(msg)

    def start(self) -> None:
        self._last = time.monotonic()

    def tick(self, running: dict[str, float], waiting: int) -> None:
        now = time.monotonic()
        if self.quiet or not running or now - self._last < self.every:
            return
        self._last = now
        calls = ", ".join(f"{label} {_ago(now - t0)}" for label, t0 in sorted(running.items(), key=lambda x: x[1]))
        line = f"still running: {calls}" + (f" (+{waiting} waiting)" if waiting else "")
        if self.tty:
            width = shutil.get_terminal_size((100, 20)).columns - 1
            line = "  " + line
            self.stream.write("\r\033[K" + (line if len(line) <= width else line[:max(width - 3, 0)] + "..."))
            self._shown = True
        else:
            self.stream.write(f"  {line}\n")
        self.stream.flush()


def _quote(calls: list[dict]) -> str:
    return "\n\n".join(f'<response agent="{c["agent"]}" role="{c["role"]}" step="{c["step"]}">\n{c["text"]}\n</response>' for c in calls)


def _context(role: Role, step: int, outputs: list[dict]) -> list[dict]:
    """What a member is shown: the current answers plus everything said about them, or everything."""
    prior = [o for o in outputs if o["step"] < step]
    if role.sees == "none":
        return []
    if role.sees == "all":
        return prior
    base = max((o["step"] for o in prior if o["kind"] == "answer"), default=0)
    return [o for o in prior if o["step"] >= base]


def _jobs(step_no: int, members: list[Member], agents: dict[str, Agent], roles: dict[str, Role], outputs: list[dict]) -> list[Job]:
    flat = [(agents[m.agent], roles[m.role]) for m in members for _ in range(m.count)]
    scouts = [a for a, r in flat if r.fanout]
    jobs = [(a, r, None) for a, r in flat if not r.fanout]
    if scouts:
        planned = next((o for o in reversed(outputs) if roles[o["role"]].leads), None)
        leads = parse_leads(planned["text"]) if planned else []
        role = next(r for _, r in flat if r.fanout)
        if not planned:  # no planning step ran: every scout gets the whole task
            leads = [{"lead": "general", "where": "the whole task", "hit": "primary evidence"}] * len(scouts)
        jobs += [(scouts[i % len(scouts)], role, lead) for i, lead in enumerate(leads)]
    return [Job(f"{step_no}.{i + 1}-{a.name}-{r.name}", step_no, a, r, lead) for i, (a, r, lead) in enumerate(jobs)]


def _prompt(meta: dict, job: Job, context: list[dict], resumed: bool, write: bool) -> str:
    parts = []
    if not resumed:
        solo = len(meta.get("roster") or ()) == 1
        parts.append((SOLO_PREAMBLE if solo else PREAMBLE).format(date=meta["today"]))
        if job.agent.instructions:
            parts.append(f"YOUR STANDING INSTRUCTIONS:\n{job.agent.instructions}")
        parts.append(f"TASK:\n{meta['task']}")
        if meta.get("attachments"):
            parts.append(meta["attachments"])
    if context:
        parts.append(f"WORK SO FAR:\n{_quote(context)}")
    if job.lead:
        parts.append(f"YOUR LEAD ({job.lead.get('lead', '')}):\nWhere to look: {job.lead.get('where', '')}\n"
                     f"What a useful finding looks like: {job.lead.get('hit', '')}")
    access = ("You may edit files in the working directory for this turn." if write
              else "This turn is read-only: do not create, edit or delete any files.")
    parts.append(f"YOUR JOB NOW ({job.role.name}):\n{job.role.prompt}\n\n{access}")
    return "\n\n".join(parts)


def threads_session(agent: Agent, role: Role, calls_in_step: int) -> bool:
    """Whether a call continues its agent's own session. Only answer-writing roles do (answer > improve > rewrite,
    build > fix): a reviewer (review, attack, break, retest, note...) always starts fresh, so an agent never judges
    work from inside the conversation that wrote it."""
    return agent.sessions and calls_in_step == 1 and not role.fanout and role.kind == "answer"


def plan_summary(steps: list[list[Member]], agents: dict[str, Agent], roles: dict[str, Role]) -> dict:
    """What a plan will cost and do, for --dry-run: call count, the count if every gate passes, and which
    calls continue an earlier session."""
    calls, if_passed, per_lead, resumes, owner = 0, None, False, [], {}
    for si, step in enumerate(steps, 1):
        per_agent = Counter()
        for m in step:
            if roles[m.role].fanout:
                per_lead = True
            else:
                calls += m.count
                per_agent[m.agent] += m.count
        for m in step:
            if not roles[m.role].fanout and threads_session(agents[m.agent], roles[m.role], per_agent[m.agent]):
                if m.agent in owner:
                    resumes.append(f"step {si} {m.agent}:{m.role} continues {m.agent}'s session from step {owner[m.agent]}")
                owner[m.agent] = si
        if if_passed is None and si < len(steps) and step and all(roles[m.role].gate for m in step):
            if_passed = calls
    return {"calls": calls, "calls_if_passed": if_passed, "plus_one_per_lead": per_lead, "sessions": resumes}


def _timeout_message(job: Job, timeout: int) -> str:
    return (f"{job.agent.name} ({job.role.name}) timed out after {timeout}s and was stopped; "
            f"give calls longer with --timeout SECONDS (this run used {timeout})")


def execute(meta: dict, store: RunStore, agents: dict[str, Agent], roles: dict[str, Role], steps: list[list[Member]], log=_log,
            quiet: bool = False, stream=None) -> dict:
    """Run every step of the plan. Calls already saved in the store are skipped, so this also resumes.

    On any exit that is not a normal return (Ctrl-C, SIGTERM, an error), every agent process still running is killed."""
    progress = Progress(log, quiet, stream)
    allow_calls()
    try:
        return _execute(meta, store, agents, roles, steps, progress)
    except BaseException:
        stop_all()
        raise
    finally:
        progress.clear()


def _execute(meta: dict, store: RunStore, agents: dict[str, Agent], roles: dict[str, Role], steps: list[list[Member]],
             progress: Progress) -> dict:
    info, log = progress.info, progress.log
    outputs: list[dict] = []  # successful calls, in order
    errors: list[dict] = []
    sessions: dict[str, dict] = {}  # agent name -> {"id": session id, "seen": tags already in that session}
    stopped, stop_step = "", 0

    for si, members in enumerate(steps, 1):
        jobs = _jobs(si, members, agents, roles, outputs)
        if not jobs:
            info(f"\n[{si}/{len(steps)}] nothing to do (no leads)")
            continue
        info(f"\n[{si}/{len(steps)}] " + " + ".join(f"{j.agent.name}:{j.role.name}" for j in jobs))
        per_agent = Counter(j.agent.name for j in jobs)
        later = {m.agent for step in steps[si:] for m in step if roles[m.role].kind == "answer" and not roles[m.role].fanout}
        pending, results = [], []
        for job in jobs:
            if prev := store.done.get(job.tag):
                results.append(prev)
                info(f"  [saved] {job.tag}")
                continue
            name = job.agent.name
            threaded = threads_session(job.agent, job.role, per_agent[name])
            sess = sessions.get(name) if threaded else None
            context = [o for o in _context(job.role, si, outputs) if not (sess and o["tag"] in sess["seen"])]
            write = bool(meta["write"] and job.role.writes)
            prompt = _prompt(meta, job, context, resumed=bool(sess), write=write)
            pending.append((job, threaded, sess, context, prompt, write))

        if pending:
            running: dict[str, float] = {}  # label -> when its call started
            lock = threading.Lock()

            def call(job: Job, label: str, **kw) -> dict:
                with lock:
                    running[label] = time.monotonic()
                try:
                    return invoke(job.agent, **kw)
                finally:
                    with lock:
                        running.pop(label, None)

            labels = Counter()
            pool = ThreadPoolExecutor(max_workers=min(meta["workers"], len(pending)))
            try:
                futs = {}
                for job, threaded, sess, context, prompt, write in pending:
                    base = f"{job.agent.name}:{job.role.name}"
                    labels[base] += 1
                    label = base if labels[base] == 1 else f"{base}#{labels[base]}"
                    fut = pool.submit(call, job, label, prompt=prompt, session=sess["id"] if sess else None,
                                      keep_session=threaded and (job.agent.name in later), write=write, cwd=meta["cwd"],
                                      timeout=meta["timeout"], keep_api_keys=meta["keep_api_keys"],
                                      spill=store.run_dir / "prompts" / f"{job.tag}.md")
                    futs[fut] = (job, threaded, sess, context, prompt, write)
                progress.start()
                left = set(futs)
                while left:
                    done, left = wait(left, timeout=min(1.0, progress.every), return_when=FIRST_COMPLETED)
                    for fut in done:
                        job, threaded, sess, context, prompt, write = futs[fut]
                        rec = {"tag": job.tag, "step": si, "agent": job.agent.name, "cli": job.agent.cli, "model": job.agent.model,
                               "role": job.role.name, "kind": job.role.kind, "write": write, "prompt": prompt,
                               "ts": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                        try:
                            out = fut.result()
                        except Exception as e:  # one member failing must not sink the others
                            why = _timeout_message(job, meta["timeout"]) if isinstance(e, AgentTimeout) else str(e)
                            rec.update(ok=False, error=why)
                            errors.append(rec)
                            log(f"  [FAIL]  {job.tag}: {why}")
                        else:
                            rec.update(ok=True, text=out["text"].strip(), seconds=out["seconds"], note=out["note"], usage=out["usage"])
                            if threaded and out.get("session"):
                                seen = sorted({*(sess["seen"] if sess else ()), *(o["tag"] for o in context), job.tag})
                                rec["session"] = {"id": out["session"], "seen": seen}
                            results.append(rec)
                            info(f"  [done]  {job.tag} ({out['seconds']}s){' [' + out['note'] + ']' if out['note'] else ''}")
                        store.record(rec)
                    with lock:
                        now_running = dict(running)
                    progress.tick(now_running, sum(1 for f in left if not f.running() and not f.done()))
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            pool.shutdown(wait=True)

        results.sort(key=lambda r: int(r["tag"].split("-")[0].split(".")[1]))
        for r in results:
            if r.get("session"):
                sessions[r["agent"]] = {"id": r["session"]["id"], "seen": set(r["session"]["seen"])}
        outputs += results
        if not results:
            raise RuntimeError(f"every call in step {si} failed")
        step_failed = any(e["step"] == si for e in errors)  # a reviewer that failed never passed the work
        if (all(roles[r["role"]].gate for r in results) and all(r["text"].strip().upper() == "PASS" for r in results)
                and si < len(steps) and not step_failed):
            stopped = f"step {si}: every reviewer replied PASS, so the remaining steps were skipped"
            stop_step = si
            info(f"  {stopped}")
            break

    last = max((o["step"] for o in outputs if o["kind"] == "answer"), default=0)
    finals = [o for o in outputs if o["step"] == last and o["kind"] == "answer"] or outputs[-1:]
    notes = [o for o in outputs if o["step"] > last and o not in finals and o["step"] != stop_step]  # no bare PASS notes
    slim = lambda c: {k: c[k] for k in ("tag", "step", "agent", "role", "text") if k in c}
    return {"ok": bool(finals), "plan": meta["plan"], "agents": meta["roster"], "run_dir": str(store.run_dir),
            "finals": [slim(c) for c in finals], "notes": [slim(c) for c in notes], "calls": [slim(c) for c in outputs],
            "errors": [{"tag": e["tag"], "agent": e["agent"], "role": e["role"], "error": e["error"]} for e in errors],
            "stopped_early": stopped, "resumed_calls": len(store.resumed)}
