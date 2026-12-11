"""A run on disk: every call is saved as it finishes, so a run can be resumed."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path


class RunError(LookupError):
    """A run name that does not match exactly one saved run."""


def atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def runs_home(out_dir: str | None = None) -> Path:
    return Path(out_dir or os.environ.get("AIHUDDLE_HOME") or Path.home() / ".aihuddle") / "runs"


def all_runs(home: Path) -> list[Path]:
    """Every saved run under home, newest first."""
    runs = [d for d in home.iterdir() if (d / "run.json").is_file()] if home.is_dir() else []
    return sorted(runs, key=lambda d: ((d / "run.json").stat().st_mtime_ns, d.name), reverse=True)


def run_status(run_dir: Path) -> str:
    """done, failed (finished with no answer, or stopped by an error) or unfinished (interrupted or still going)."""
    report, stopped = run_dir / "report.json", run_dir / "stopped.json"
    try:
        if report.is_file():
            return "done" if json.loads(report.read_text(encoding="utf-8")).get("ok") else "failed"
        if stopped.is_file():
            return "unfinished" if json.loads(stopped.read_text(encoding="utf-8")).get("interrupted") else "failed"
    except (OSError, json.JSONDecodeError):
        return "unfinished"
    return "unfinished"


def run_summary(run_dir: Path) -> dict:
    """One line's worth about a run: id, when, plan, status, task (first line), and for a continued run its follow-up."""
    try:
        meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        meta = {}
    when = meta.get("started") or datetime.fromtimestamp((run_dir / "run.json").stat().st_mtime).isoformat(timespec="seconds")
    task = (meta.get("task") or "").strip()
    follow = (meta.get("follow_up") or "").strip()
    try:
        early = bool(json.loads((run_dir / "report.json").read_text(encoding="utf-8")).get("stopped_early"))
    except (OSError, json.JSONDecodeError):
        early = False
    return {"id": run_dir.name, "run_dir": str(run_dir), "when": when, "plan": meta.get("plan", ""),
            "status": run_status(run_dir), "task": task.splitlines()[0] if task else "",
            "continues": meta.get("continues"), "follow_up": follow.splitlines()[0] if follow else None,
            "stopped_early": early}


def find_run(home: Path, ref: str | None = None, finished: bool = False) -> Path:
    """A run from a directory path, a run id, or a unique prefix of one. No ref (or "latest"): the newest
    run, or with finished=True the newest one that has a report."""
    if ref in (None, "", "latest"):
        runs = [d for d in all_runs(home) if not finished or (d / "report.json").is_file()]
        if not runs:
            raise RunError(f"no {'finished ' if finished else ''}runs saved under {home}")
        return runs[0]
    path = Path(ref).expanduser()
    if (path / "run.json").is_file():
        return path
    if (home / ref / "run.json").is_file():
        return home / ref
    matches = [d for d in all_runs(home) if d.name.startswith(ref)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise RunError(f"{ref!r} matches {len(matches)} runs ({', '.join(d.name for d in matches[:5])}); give more of the id")
    raise RunError(f"no run matches {ref!r}; `huddle runs` lists them")


def load_calls(run_dir: Path) -> list[dict]:
    """The successful calls saved so far, in the order they finished."""
    events, calls = run_dir / "events.jsonl", []
    if events.is_file():
        for line in events.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("ok"):
                calls.append({k: rec[k] for k in ("tag", "step", "agent", "role", "text") if k in rec})
    return calls


class RunStore:
    def __init__(self, run_dir: Path, meta: dict):
        self.run_dir, self.meta = run_dir, meta
        self.events, self.calls_dir = run_dir / "events.jsonl", run_dir / "calls"
        self.calls_dir.mkdir(parents=True, exist_ok=True)
        self.done: dict[str, dict] = {}
        self.resumed: set[str] = set()
        if not (run_dir / "run.json").exists():
            atomic_write(run_dir / "run.json", json.dumps(meta, indent=2, ensure_ascii=False))
        if self.events.is_file():
            for line in self.events.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("ok") and rec.get("tag"):
                    self.done[rec["tag"]] = rec
                    self.resumed.add(rec["tag"])

    @classmethod
    def open(cls, run_dir: Path) -> "RunStore":
        return cls(run_dir, json.loads((run_dir / "run.json").read_text(encoding="utf-8")))

    def record(self, rec: dict) -> None:
        with self.events.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
        ok = rec.get("ok")
        if ok:
            self.done[rec["tag"]] = rec
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", rec["tag"])
        md = [f"# [{'OK' if ok else 'FAIL'}] {rec['tag']}",
              f"- agent `{rec['agent']}` ({rec.get('cli', '')}{', ' + rec['model'] if rec.get('model') else ''}) | role `{rec['role']}`"
              f" | {'write' if rec.get('write') else 'read-only'} | {rec.get('seconds', 0)}s | {rec.get('ts', '')}",
              f"\n## Prompt\n{rec.get('prompt', '')}",
              f"\n## {'Output' if ok else 'Error'}\n{rec.get('text') if ok else rec.get('error', '')}"]
        atomic_write(self.calls_dir / f"{slug}{'' if ok else '.FAILED'}.md", "\n".join(md) + "\n")

    def mark_stopped(self, why: str, interrupted: bool) -> None:
        """Note why a run stopped early, so `huddle runs` can tell failed from interrupted."""
        atomic_write(self.run_dir / "stopped.json", json.dumps({"why": why, "interrupted": interrupted}, ensure_ascii=False))

    def save_report(self, res: dict) -> Path:
        parts = [f"# huddle: {res['plan']}", f"\n## Task\n{self.meta['task']}"]
        parts += [f"\n## Final answer ({f['agent']})\n{f['text']}" for f in res["finals"]]
        parts += [f"\n## {n['role'].capitalize()} ({n['agent']})\n{n['text']}" for n in res["notes"]]
        if res["errors"]:
            parts.append("\n## Failed calls\n" + "\n".join(f"- `{e['tag']}`: {e['error']}" for e in res["errors"]))
        parts.append("\n---\n\n## Every call, in order")
        parts += [f"\n### {c['tag']}\n{c['text']}" for c in res["calls"]]
        atomic_write(self.run_dir / "report.md", "\n".join(parts) + "\n")
        atomic_write(self.run_dir / "report.json", json.dumps(res, indent=2, ensure_ascii=False))
        return self.run_dir / "report.md"
