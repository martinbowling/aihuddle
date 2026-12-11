"""Regression tests for bugs found in review: one test (or a few) per finding, against stand-in agents."""
import json
import os
import re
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aihuddle.plan import parse  # noqa: E402
from test_engine import alive  # noqa: E402

POSIX = os.name == "posix"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin, self.home, self.work = self.tmp / "bin", self.tmp / "user", self.tmp / "work"
        for d in (self.bin, self.home, self.work):
            d.mkdir()
        shutil.copy(FAKE, self.bin / "claude")
        (self.bin / "claude").chmod(0o755)
        (self.bin / "python3").symlink_to(sys.executable)  # for the stand-in's #! line
        self.log, self.pids = self.tmp / "log.jsonl", self.tmp / "pids.txt"
        self.py, self.fake = json.dumps(sys.executable), json.dumps(str(FAKE))
        self.cfg = self.tmp / "cfg.toml"
        self.write_cfg()
        self.env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY") and not k.startswith(("FAKE_", "AIHUDDLE_"))}
        self.env.update(PATH=str(self.bin), HOME=str(self.home), FAKE_LOG=str(self.log), FAKE_PIDS=str(self.pids),
                        AIHUDDLE_HOME=str(self.tmp / "runs"), AIHUDDLE_RETRY_DELAY="0", PYTHONPATH=str(ROOT))

    def tearDown(self):
        for pid in (int(x) for x in self.pids.read_text().split()) if self.pids.exists() else ():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def agent(self, name, extra="read_args = [\"--read-only\"]\n"):
        return f'[agents.{name}]\ncommand = [{self.py}, {self.fake}, "--name", "{name}"]\n{extra}'

    def write_cfg(self, extra=""):
        self.cfg.write_text("".join(self.agent(n) for n in "abc") + extra)

    def huddle(self, *args, cfg=True, stdin=None, **env):
        extra = ["--config", str(self.cfg)] if cfg else []
        return subprocess.run([sys.executable, "-m", "aihuddle", *args, *extra], capture_output=True, text=True,
                              env={**self.env, **env}, cwd=self.work, timeout=60,
                              **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}))

    def ok(self, *args, **kw):
        p = self.huddle(*args, **kw)
        self.assertEqual(p.returncode, 0, p.stderr)
        time.sleep(0.01)  # runs are ordered by when they started
        return p

    def calls(self, name=None):
        rows = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if name in (None, r["name"]) and r["argv"] != ["--version"]]

    def runs(self):
        return json.loads(self.huddle("runs", "--json", cfg=False).stdout)["runs"]


class WriteOnlyAgents(Base):
    """Agents that cannot be held to read-only must never take a read-only role, even with --write."""

    def setUp(self):
        super().setUp()
        self.write_cfg(self.agent("w", 'readonly_ok = false\nwrite_args = ["--can-write"]\n'))

    def test_named_in_a_read_only_role_is_refused(self):
        p = self.huddle("t", "-a", "a,w", "--write", "-p", "a:build > w:attack", "--dry-run")
        self.assertEqual(p.returncode, 1)
        self.assertIn("agent 'w' cannot be held to read-only, so it can only take build/fix roles", p.stderr)

    def test_selectors_pass_over_them_in_read_only_roles(self):
        plan = json.loads(self.ok("t", "-a", "w,a", "--write", "-p", "ship", "--dry-run", "--json").stdout)["plan"]
        self.assertEqual(plan, "w:build > a:attack > w:fix > a:retest")
        plan = json.loads(self.ok("t", "--write", "-p", "all:review", "--dry-run", "--json").stdout)["plan"]
        self.assertNotIn("w:", plan)

    def test_parse_directly(self):
        steps = parse("@2:attack + others:break", ["claude", "amp"], write_only=frozenset({"amp"}))
        self.assertEqual([str(m) for m in steps[0]], ["claude:attack", "claude:break"])


class GateWithFailures(Base):
    def test_a_failed_reviewer_does_not_count_as_a_pass(self):
        p = self.huddle("t", "-p", "a > b:attack + c:break > a:rewrite", "--json", FAKE_FAIL="b", FAKE_PASS="1")
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)
        self.assertEqual(res["stopped_early"], "")
        self.assertEqual(res["finals"][0]["text"], "<<a rewrite>>")

    def test_stopping_early_keeps_stdout_to_the_answer(self):
        p = self.ok("t", "-p", "a > b:attack > a:rewrite", FAKE_PASS="1")
        self.assertEqual(p.stdout, "<<a answer>>\n")
        self.assertIn("replied PASS", p.stderr)
        self.assertEqual(self.runs()[0]["stopped_early"], True)
        self.assertIn("done (early)", self.huddle("runs", cfg=False).stdout)


class ProcessOutput(Base):
    @unittest.skipUnless(POSIX, "process groups are POSIX")
    def test_a_helper_holding_the_pipes_open_does_not_hang_the_call(self):
        t0 = time.monotonic()
        p = self.huddle("t", "-p", "a", "--timeout", "20", FAKE_CHILD="inherit")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "<<a answer>>"), p.stderr)
        self.assertLess(time.monotonic() - t0, 12)
        helper = [int(x) for x in self.pids.read_text().split()][-1]
        time.sleep(0.2)
        self.assertFalse(alive(helper))  # the helper it left behind was stopped

    def test_invalid_utf8_in_output_is_replaced_not_fatal(self):
        p = self.huddle("t", "-p", "a", FAKE_BADBYTE="a")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), "<<a answer>> �")

    @unittest.skipUnless(POSIX, "C locale")
    def test_non_ascii_task_under_a_non_utf8_locale(self):
        (self.work / "task.txt").write_text("café task", encoding="utf-8")
        p = self.huddle("-f", "task.txt", "-p", "a", LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("café task", self.calls("a")[0]["prompt"])


class CustomCommandAgents(Base):
    def test_no_read_args_means_not_held_to_read_only(self):
        self.write_cfg(self.agent("x", "") + self.agent("chat", "readonly_ok = true\n"))
        rows = {r["name"]: r for r in json.loads(self.ok("agents", "--json").stdout)["agents"]}
        self.assertEqual((rows["x"]["read_only_enforced"], rows["a"]["read_only_enforced"], rows["chat"]["read_only_enforced"]),
                         (False, True, True))
        p = self.huddle("t", "-a", "x")
        self.assertEqual(p.returncode, 1)
        self.assertIn("--write", p.stderr)

    def test_names_that_break_plans_are_refused(self):
        for name in ('"my bot"', "all", "others"):
            self.cfg.write_text(f'[agents.{name}]\ncommand = ["x"]\nreadonly_ok = true\n')
            p = self.huddle("t", "--dry-run")
            self.assertEqual(p.returncode, 1, name)
            self.assertIn(str(self.cfg), p.stderr)
            self.assertNotIn("Traceback", p.stderr)


class Resume(Base):
    def test_resume_runs_the_saved_steps_not_a_reparsed_plan(self):
        self.assertEqual(self.huddle("t", "-p", "a > b", FAKE_FAIL="b").returncode, 1)
        run = Path(self.runs()[0]["run_dir"])
        meta = json.loads((run / "run.json").read_text())
        self.assertEqual(meta["steps"], [[{"agent": "a", "role": "answer", "count": 1}], [{"agent": "b", "role": "improve", "count": 1}]])
        meta["plan"] = "not a plan at all >"
        (run / "run.json").write_text(json.dumps(meta))
        self.assertEqual(self.ok("resume").stdout.strip(), "<<b improve>>")

    def test_resume_with_nothing_unfinished_or_no_runs(self):
        p = self.huddle("resume", cfg=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("no runs saved under", p.stderr)
        self.ok("t", "-p", "a")
        p = self.huddle("resume", cfg=False)
        self.assertEqual((p.returncode, p.stdout), (0, ""))
        self.assertIn("nothing to resume", p.stderr)

    def test_resume_accepts_a_run_id_prefix(self):
        self.assertEqual(self.huddle("t", "-p", "a > b", FAKE_FAIL="b").returncode, 1)
        run_id = self.runs()[0]["id"]
        self.assertEqual(self.ok("resume", run_id[:15], cfg=False).stdout.strip(), "<<b improve>>")


class Continue(Base):
    def test_a_follow_up_starting_with_a_number_keeps_it(self):
        self.ok("first", "-p", "a")
        p = self.ok("continue", "2", "more", "tests", "please", "--json")
        meta = json.loads((Path(json.loads(p.stdout)["run_dir"]) / "run.json").read_text())
        self.assertTrue(meta["task"].endswith("FOLLOW-UP:\n2 more tests please"))
        self.assertEqual(meta["follow_up"], "2 more tests please")
        self.assertIn("follow-up: 2 more tests please", self.huddle("runs", cfg=False).stdout)

    def test_a_run_id_alone_is_not_a_follow_up(self):
        self.ok("first", "-p", "a")
        run_id = self.runs()[0]["id"]
        p = self.huddle("continue", run_id, "--dry-run")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no follow-up given for run", p.stderr)
        self.assertEqual(self.calls(), [self.calls()[0]])  # only the first run's call

    def test_a_run_id_that_matches_no_run_or_several_is_an_error(self):
        self.ok("first", "-p", "a")
        self.ok("second", "-p", "a")
        p = self.huddle("continue", "19990101-1", "what changes", "--dry-run")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no run matches", p.stderr)
        p = self.huddle("continue", self.runs()[0]["id"][:9], "what changes", "--dry-run")
        self.assertEqual(p.returncode, 1)
        self.assertIn("matches 2 runs", p.stderr)

    def test_dry_run_and_header_say_which_run_is_continued(self):
        self.ok("the first task", "-p", "b")
        run_id = self.runs()[0]["id"]
        p = self.ok("continue", "next", "--dry-run")
        self.assertIn(f"continues: {run_id} (the first task)", p.stdout)
        self.assertIn("plan:   b:answer", p.stdout)
        self.assertIn(f"continues: {run_id}", self.ok("continue", "next").stderr)


class Stdin(Base):
    def test_piped_text_is_added_to_a_task_argument(self):
        self.ok("Summarise this", "-p", "a", stdin="LOG LINE ONE\nLOG LINE TWO\n")
        prompt = self.calls("a")[0]["prompt"]
        self.assertIn("TASK:\nSummarise this\n\nINPUT (from stdin):\nLOG LINE ONE\nLOG LINE TWO", prompt)

    def test_piped_text_alone_is_the_task_and_continue_takes_it_too(self):
        self.ok("-p", "a", stdin="piped task")
        self.assertIn("TASK:\npiped task", self.calls("a")[0]["prompt"])
        self.ok("continue", "explain this", stdin="TRACEBACK HERE")
        self.assertIn("FOLLOW-UP:\nexplain this\n\nINPUT (from stdin):\nTRACEBACK HERE", self.calls("a")[-1]["prompt"])


class ConfigErrors(Base):
    def check(self, text, expect):
        self.cfg.write_text(text)
        p = self.huddle("x", "--dry-run")
        self.assertEqual(p.returncode, 1, text)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn(str(self.cfg), p.stderr)
        self.assertIn(expect, p.stderr)

    def test_broken_or_mistyped_config_says_which_file_and_key(self):
        self.check("roster = [", "invalid TOML")
        self.check("[roles]\nsecurity = 5\n", "roles.security must be")
        self.check('roster = "claude"\n', "roster must be a list")
        self.check('[agents.x]\ncommand = "mytool {prompt}"\n', "agents.x.command must be a list")
        self.check('[roles.r]\nprompt = "p"\nkind = "big"\n', "roles.r.kind must be")
        self.check('default_plan = "nonsense"\n', "default_plan 'nonsense' in")

    def test_unknown_top_level_key_warns(self):
        self.cfg.write_text('rosterr = ["claude"]\n')
        p = self.ok("x", "--dry-run")
        self.assertIn("unknown key 'rosterr'", p.stderr)

    def test_roster_agent_not_installed_is_skipped_with_a_warning(self):
        self.cfg.write_text('roster = ["claude", "codex"]\n')
        p = self.ok("x", "-p", "claude", "--dry-run")
        self.assertIn("roster in", p.stderr)
        self.assertIn("skipping codex", p.stderr)
        self.assertIn("npm i -g @openai/codex", p.stderr)
        doctor = self.huddle("doctor")
        self.assertIn("roster in", doctor.stdout)
        self.assertIn("lists codex, which is not installed", doctor.stdout)
        self.assertFalse(any(line != line.rstrip() for line in doctor.stdout.splitlines()))


class Sessions(Base):
    def test_a_reviewer_starts_fresh_even_when_it_wrote_the_work(self):
        self.ok("ZEBRA", "-p", "claude > claude:attack > claude:rewrite")
        answer, attack, rewrite = self.calls("claude")
        self.assertNotIn("--resume", attack["argv"])
        self.assertIn("ZEBRA", attack["prompt"])
        self.assertIn("<<claude answer>>", attack["prompt"])
        self.assertEqual(rewrite["argv"][rewrite["argv"].index("--resume") + 1], "sess-1")
        self.assertIn("<<claude attack>>", rewrite["prompt"])
        self.assertNotIn("ZEBRA", rewrite["prompt"])


class Messages(Base):
    def test_errors_say_what_to_do(self):
        cases = [(("x", "-p", "foo"), "'foo' is not a formation, saved plan or agent"),
                 (("-f", "nope.txt"), "cannot read task file nope.txt: no such file"),
                 (("x", "-a", "claude,codex"), "install: npm i -g @openai/codex"),
                 (("x", "-p", "a >"), "empty step after the last '>'")]
        for args, expect in cases:
            p = self.huddle(*args, "--dry-run")
            self.assertEqual(p.returncode, 1, args)
            self.assertIn(expect, p.stderr, args)
        self.write_cfg('[agents.mytool]\ncommand = ["mytool-not-here"]\nreadonly_ok = true\n')
        self.assertIn("command 'mytool-not-here' was not found on PATH", self.huddle("x", "-a", "mytool", "--dry-run").stderr)

    def test_help_matches_behaviour(self):
        text = " ".join(self.huddle("continue", "--help", cfg=False).stdout.split())
        self.assertIn("the earlier run's directory", text)
        self.assertIn("the earlier run's lead", text)
        text = " ".join(self.huddle("run", "--help", cfg=False).stdout.split())
        self.assertIn("roster from config", text)

    def test_dry_run_shows_calls_cwd_and_wrapping(self):
        p = self.ok("Is this safe?", "-p", "gauntlet", "-a", "a", "--dry-run")
        self.assertIn("calls:  5 (3 if every attacker replies PASS)", p.stdout)
        self.assertIn(f"cwd:    {self.work.resolve()}", p.stdout)
        self.assertIn("@2, @3 wrap back to an earlier agent", p.stdout)
        res = json.loads(self.ok("t", "-p", "claude > claude:review > claude:final", "--dry-run", "--json").stdout)
        self.assertEqual((res["calls"], res["calls_if_passed"]), (3, None))
        self.assertEqual(res["sessions"], ["step 3 claude:final continues claude's session from step 1"])
        (self.work / "small.txt").write_text("hi\n")
        self.assertRegex(self.ok("t", "-p", "a", "--attach", "small.txt", "--dry-run").stdout, r"attach: 1 file, \d+ bytes: small.txt")

    def test_solo_prompt_and_attachment_paths(self):
        sub = self.work / "proj"
        sub.mkdir()
        (sub / "crash.log").write_text("boom\n")
        self.ok("t", "-p", "a", "-C", "proj", "--attach", "proj/crash.log")
        prompt = self.calls("a")[0]["prompt"]
        self.assertNotIn("one of several AI agents", prompt)
        self.assertIn('<file path="crash.log">', prompt)  # relative to the agent's working directory
        self.assertIn("relative to your working directory", prompt)
        self.ok("t", "-p", "a > b")
        self.assertIn("one of several AI agents", self.calls("b")[0]["prompt"])


if __name__ == "__main__":
    unittest.main()
