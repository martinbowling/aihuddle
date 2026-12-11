"""End-to-end tests for the run engine: clean cancellation, timeouts, live progress and --attach."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).resolve().parent / "fake_agent.py"
sys.path.insert(0, str(ROOT))

from aihuddle.engine import gather_attachments  # noqa: E402

POSIX = os.name == "posix"


def alive(pid: int) -> bool:
    """True while a process exists and is not a zombie waiting to be reaped."""
    stat = Path(f"/proc/{pid}/stat")
    if stat.parent.parent.is_dir() and Path("/proc/self").exists():
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
        except (OSError, IndexError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log, self.pids = self.tmp / "log.jsonl", self.tmp / "pids.txt"
        py, fake = json.dumps(sys.executable), json.dumps(str(FAKE))
        self.cfg = self.tmp / "cfg.toml"
        self.cfg.write_text("".join(f'[agents.{n}]\ncommand = [{py}, {fake}, "--name", "{n}"]\nread_args = ["--read-only"]\n' for n in "ab"))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "AIHUDDLE_"))}
        self.env.update(FAKE_LOG=str(self.log), FAKE_PIDS=str(self.pids), AIHUDDLE_HOME=str(self.tmp / "home"),
                        AIHUDDLE_RETRY_DELAY="0", PYTHONPATH=str(ROOT))
        self.spawned: list[int] = []

    def tearDown(self):
        for pid in self.read_pids():  # never leave a stray fake behind, even when a test fails
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def argv(self, *args):
        return [sys.executable, "-m", "aihuddle", *args, "--config", str(self.cfg)]

    def huddle(self, *args, **env):
        return subprocess.run(self.argv(*args), capture_output=True, text=True, env={**self.env, **env}, cwd=self.tmp,
                              stdin=subprocess.DEVNULL, timeout=60)

    def calls(self, name=None):
        rows = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if name in (None, r["name"])]

    def run_dirs(self) -> list[Path]:
        home = self.tmp / "home" / "runs"
        return sorted(home.iterdir()) if home.is_dir() else []

    def read_pids(self) -> list[int]:
        return [int(x) for x in self.pids.read_text().split()] if self.pids.exists() else []

    def wait_for(self, cond, seconds=20.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def start_and_stop(self, sig, *args, expect_pids=4):
        """Start a run whose agents hang (each with a child), wait until all are up, send `sig`, return (rc, stderr, pids)."""
        err = self.tmp / "stderr.txt"
        with err.open("w") as fp:
            proc = subprocess.Popen(self.argv(*args), stdout=subprocess.PIPE, stderr=fp, text=True, cwd=self.tmp,
                                    stdin=subprocess.DEVNULL, env={**self.env, "FAKE_SLEEP": "120", "FAKE_CHILD": "1"})
            try:
                self.assertTrue(self.wait_for(lambda: len(self.read_pids()) >= expect_pids), "the fake agents never started")
                time.sleep(0.3)
                proc.send_signal(sig)
                proc.communicate(timeout=20)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        return proc.returncode, err.read_text(), self.read_pids()

    # 1. clean cancellation

    @unittest.skipUnless(POSIX, "process groups are POSIX")
    def test_ctrl_c_kills_every_agent_and_its_children_then_resume_finishes(self):
        rc, err, pids = self.start_and_stop(signal.SIGINT, "t", "-p", "a + b")
        self.assertEqual(rc, 130, err)
        self.assertIn("resume: huddle resume", err)
        self.assertEqual(len(pids), 4)  # two agents, each with a child
        self.assertTrue(self.wait_for(lambda: not any(alive(p) for p in pids), 5),
                        f"still running after huddle exited: {[p for p in pids if alive(p)]}")
        p = self.huddle("resume")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("<<a answer>>", p.stdout)

    @unittest.skipUnless(POSIX, "process groups are POSIX")
    def test_sigterm_stops_like_ctrl_c(self):
        rc, err, pids = self.start_and_stop(signal.SIGTERM, "t", "-p", "a", expect_pids=2)
        self.assertEqual(rc, 130, err)
        self.assertIn("resume: huddle resume", err)
        self.assertTrue(self.wait_for(lambda: not any(alive(p) for p in pids), 5),
                        f"still running after huddle exited: {[p for p in pids if alive(p)]}")
        stopped = json.loads((self.run_dirs()[-1] / "stopped.json").read_text())
        self.assertEqual(stopped["interrupted"], True)

    # 4. timeouts

    @unittest.skipUnless(POSIX, "process groups are POSIX")
    def test_timeout_names_agent_and_role_suggests_flag_and_kills_children(self):
        t0 = time.monotonic()
        p = self.huddle("t", "-p", "a + b", "--timeout", "1", "--json", FAKE_SLEEP="a=120", FAKE_CHILD="1")
        self.assertLess(time.monotonic() - t0, 30)
        self.assertEqual(p.returncode, 0, p.stderr)  # b still answered
        res = json.loads(p.stdout)
        self.assertEqual(len(res["errors"]), 1)
        why = res["errors"][0]["error"]
        self.assertIn("a (answer) timed out after 1s", why)
        self.assertIn("--timeout", why)
        self.assertIn("timed out", p.stderr)
        self.assertEqual(len(self.calls("a")), 1)  # a timeout is not retried
        pids = self.read_pids()
        self.assertTrue(self.wait_for(lambda: not any(alive(x) for x in pids), 5),
                        f"still running after the timeout: {[x for x in pids if alive(x)]}")

    # 2. progress

    def test_progress_lines_on_stderr_only_and_quiet_silences_them(self):
        p = self.huddle("t", "-p", "a + b", FAKE_SLEEP="a=1.5", AIHUDDLE_PROGRESS_EVERY="0.3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("still running: a:answer", p.stderr)
        self.assertNotIn("still running", p.stdout)
        self.assertNotIn("\r", p.stderr)  # not a terminal: plain lines only
        self.assertEqual(p.stdout.strip(), "## a\n\n<<a answer>>\n\n## b\n\n<<b answer>>")

        p = self.huddle("t", "-p", "a + b", "--quiet", FAKE_SLEEP="a=1", AIHUDDLE_PROGRESS_EVERY="0.3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("still running", p.stderr)
        self.assertNotIn("[done]", p.stderr)
        self.assertIn("<<b answer>>", p.stdout)

        p = self.huddle("t", "-p", "a + b", "-q", FAKE_FAIL="a")
        self.assertIn("[FAIL]", p.stderr)  # errors still print

    def test_progress_is_rate_limited_when_not_a_terminal(self):
        p = self.huddle("t", "-p", "a", FAKE_SLEEP="1.5")  # default: at most every 30s
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("still running", p.stderr)

    @unittest.skipUnless(POSIX, "needs a pseudo-terminal")
    def test_progress_on_a_terminal_is_one_updating_line(self):
        import pty
        master, slave = pty.openpty()
        try:
            proc = subprocess.Popen(self.argv("t", "-p", "a"), stdout=subprocess.PIPE, stderr=slave, stdin=subprocess.DEVNULL,
                                    cwd=self.tmp, env={**self.env, "FAKE_SLEEP": "2.5"})
            os.close(slave)
            slave = None
            chunks = []
            while True:
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
            out, _ = proc.communicate(timeout=30)
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)
        err = b"".join(chunks).decode(errors="replace")
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("still running: a:answer", err)
        self.assertIn("\r\033[K", err)
        self.assertGreaterEqual(err.count("still running"), 2)  # updated in place
        self.assertEqual(out.decode().strip(), "<<a answer>>")

    # 3. --attach

    def make_tree(self):
        src = self.tmp / "src"
        (src / "pkg").mkdir(parents=True)
        (src / "node_modules" / "lib").mkdir(parents=True)
        (src / ".git").mkdir()
        (src / "pkg" / "__pycache__").mkdir()
        (src / "main.py").write_text("print('MAIN_MARKER')\n")
        (src / "pkg" / "util.py").write_text("UTIL_MARKER = 1\n")
        (src / "node_modules" / "lib" / "x.js").write_text("NODE_MARKER")
        (src / ".git" / "config").write_text("GIT_MARKER")
        (src / "pkg" / "__pycache__" / "util.cpython.pyc").write_bytes(b"\0\0")
        (src / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0binary")
        (src / ".env").write_text("SECRET_MARKER=1\n")
        (self.tmp / "notes.txt").write_text("NOTES_MARKER\n")

    def test_attach_puts_files_in_the_task_and_resume_keeps_them(self):
        self.make_tree()
        p = self.huddle("review this", "-p", "a > b", "--attach", "src", "--attach", "notes.txt", FAKE_FAIL="b")
        self.assertEqual(p.returncode, 1)
        prompt = self.calls("a")[0]["prompt"]
        self.assertIn("ATTACHED FILES", prompt)
        for path, marker in (("src/main.py", "MAIN_MARKER"), ("src/pkg/util.py", "UTIL_MARKER"), ("notes.txt", "NOTES_MARKER")):
            self.assertIn(f'<file path="{path}">', prompt)
            self.assertIn(marker, prompt)
        for junk in ("NODE_MARKER", "GIT_MARKER", "PNG", "logo.png", "SECRET_MARKER"):
            self.assertNotIn(junk, prompt)
        self.assertLess(prompt.index("review this"), prompt.index("ATTACHED FILES"))
        self.assertIn("warning", p.stderr)
        self.assertIn("src/logo.png (binary)", p.stderr)
        self.assertIn("src/node_modules/ (junk directory)", p.stderr)
        self.assertIn("src/.git/ (junk directory)", p.stderr)
        self.assertIn("src/.env (may hold secrets", p.stderr)

        run_dir = self.run_dirs()[-1]
        meta = json.loads((run_dir / "run.json").read_text())
        self.assertEqual(meta["attached"], ["src/main.py", "src/pkg/util.py", "notes.txt"])
        self.assertEqual(meta["task"], "review this")

        (self.tmp / "notes.txt").write_text("CHANGED_SINCE\n")  # resume uses the task as it was
        p = self.huddle("resume")
        self.assertEqual(p.returncode, 0, p.stderr)
        later = self.calls("b")[-1]["prompt"]
        self.assertIn("NOTES_MARKER", later)
        self.assertNotIn("CHANGED_SINCE", later)

    def test_attach_limit_cuts_then_skips(self):
        d = self.tmp / "docs"
        d.mkdir()
        for n in "123":
            (d / f"{n}.txt").write_text(n * 600)
        p = self.huddle("t", "-p", "a", "--attach", "docs", "--attach-limit", "1KB")
        self.assertEqual(p.returncode, 0, p.stderr)
        prompt = self.calls("a")[0]["prompt"]
        self.assertIn("1" * 600, prompt)
        self.assertIn("2" * 424, prompt)
        self.assertNotIn("2" * 425, prompt)
        self.assertIn("[cut here", prompt)
        self.assertNotIn("docs/3.txt", prompt)
        self.assertIn("docs/2.txt (cut to 424 of 600 bytes", p.stderr)
        self.assertIn("docs/3.txt (over the 1 KB attach limit)", p.stderr)

    def test_attach_errors(self):
        p = self.huddle("t", "-p", "a", "--attach", "missing.txt")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no such file or directory: missing.txt", p.stderr)
        self.assertEqual(self.calls(), [])
        p = self.huddle("t", "-p", "a", "--attach", "x", "--attach-limit", "lots")
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a size", p.stderr)

    def test_attach_in_dry_run(self):
        self.make_tree()
        p = self.huddle("t", "-p", "a", "--attach", "src", "--dry-run", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["attached"], ["src/main.py", "src/pkg/util.py"])
        self.assertEqual(self.calls(), [])

    def test_gather_attachments_directly(self):
        f = self.tmp / "one.txt"
        f.write_text("hello")
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            text, files, skipped = gather_attachments(["one.txt", str(f)])  # the same file twice counts once
        finally:
            os.chdir(cwd)
        self.assertEqual((files, skipped), (["one.txt"], []))
        self.assertTrue(text.startswith("ATTACHED FILES (1 file "))
        self.assertIn('<file path="one.txt">\nhello\n</file>', text)


if __name__ == "__main__":
    unittest.main()
