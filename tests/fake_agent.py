#!/usr/bin/env python3
"""Stand-in agent CLI for tests. Invoked under different names to imitate different CLIs.

Called as `claude` it speaks Claude Code's JSON output; otherwise it is a plain text-in, text-out agent (`--name X`, prompt on stdin or as last arg).

Optional env vars: FAKE_SLEEP (seconds, or "a=5,b=1" per agent) waits before answering; FAKE_CHILD=1 first starts a
long-lived child process (like a CLI's helper or MCP server), and FAKE_CHILD=inherit lets that child keep this
process's stdout and stderr open; FAKE_PIDS is a file each process appends its pid to; FAKE_BADBYTE=a,b makes those
agents print a byte that is not valid UTF-8.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

argv, me = sys.argv[1:], Path(sys.argv[0]).name
log = Path(os.environ["FAKE_LOG"])


def record(**kw):
    with log.open("a") as fp:
        fp.write(json.dumps(kw) + "\n")


name = "claude" if me == "claude" else argv[argv.index("--name") + 1]
inline = "--arg" in argv
prompt = argv[-1] if inline else sys.stdin.buffer.read().decode("utf-8")  # like the real CLIs, whatever the locale
if lead := re.search(r"YOUR LEAD \(L(\d+)\)", prompt):  # parallel scouts log in lead order, so tests can rely on it
    time.sleep(0.15 * (int(lead[1]) - 1))
record(name=name, argv=argv[:-1] if inline else argv, prompt=prompt)
if name in os.environ.get("FAKE_FAIL", "").split(","):
    print("boom", file=sys.stderr)
    sys.exit(3)
if os.environ.get("FAKE_PIDS"):
    with open(os.environ["FAKE_PIDS"], "a") as fp:
        fp.write(f"{os.getpid()}\n")
if os.environ.get("FAKE_CHILD"):
    code = ("import os, sys, time\nwith open(sys.argv[1], 'a') as fp: fp.write(f'{os.getpid()}\\n')\ntime.sleep(300)")
    keep = os.environ["FAKE_CHILD"] == "inherit"  # like a daemon or dev server started with `&`
    subprocess.Popen([sys.executable, "-c", code, os.environ.get("FAKE_PIDS", os.devnull)], stdin=subprocess.DEVNULL,
                     stdout=None if keep else subprocess.DEVNULL, stderr=None if keep else subprocess.DEVNULL)
if sleep := os.environ.get("FAKE_SLEEP"):
    waits = dict(x.split("=", 1) for x in sleep.split(",")) if "=" in sleep else {name: sleep}
    time.sleep(float(waits.get(name, 0)))
role = (re.search(r"YOUR JOB NOW \((\w+)\)", prompt) or [None, "file"])[1]
if role in ("plan", "gaps"):
    text = json.dumps([{"lead": f"L{i}", "where": f"place {i}", "hit": "x"} for i in range(1, 4)])
elif role in ("attack", "break") and os.environ.get("FAKE_PASS"):
    text = "PASS"
else:
    text = f"<<{name} {role}>>"
if name in os.environ.get("FAKE_BADBYTE", "").split(","):
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode() + b" \xff\n")
    sys.exit(0)
if me == "claude":
    sid = argv[argv.index("--resume") + 1] if "--resume" in argv else "sess-1"
    print(json.dumps({"type": "result", "is_error": False, "result": text, "session_id": sid, "usage": {}}))
else:
    print(text)
