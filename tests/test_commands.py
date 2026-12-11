"""End-to-end tests for doctor, init, runs, show, continue and the bare command, against stand-in agents."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).resolve().parent / "fake_agent.py"
sys.path.insert(0, str(ROOT))

from aihuddle.config import load  # noqa: E402


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin, self.home, self.work = self.tmp / "bin", self.tmp / "user", self.tmp / "work"
        for d in (self.bin, self.home, self.work):
            d.mkdir()
        shutil.copy(FAKE, self.bin / "claude")
        (self.bin / "claude").chmod(0o755)
        (self.bin / "python3").symlink_to(sys.executable)  # for the stand-in's #! line
        self.log = self.tmp / "log.jsonl"
        py, fake = json.dumps(sys.executable), json.dumps(str(FAKE))
        self.cfg = self.tmp / "cfg.toml"
        self.cfg.write_text("".join(f'[agents.{n}]\ncommand = [{py}, {fake}, "--name", "{n}"]\nread_args = ["--read-only"]\n' for n in "ab"))
        # Only the stand-ins are on PATH, so no real agent CLI is ever started; HOME keeps the real config out.
        self.env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        self.env.update(PATH=str(self.bin), HOME=str(self.home), FAKE_LOG=str(self.log), AIHUDDLE_HOME=str(self.tmp / "runs"),
                        AIHUDDLE_RETRY_DELAY="0", PYTHONPATH=str(ROOT))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def huddle(self, *args, cfg=True, **env):
        extra = ["--config", str(self.cfg)] if cfg and args[:1] not in (("runs",), ("show",)) else []
        return subprocess.run([sys.executable, "-m", "aihuddle", *args, *extra], capture_output=True, text=True,
                              env={**self.env, **env}, cwd=self.work, stdin=subprocess.DEVNULL)

    def calls(self, name=None):
        rows = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if name in (None, r["name"])]

    def prompts(self):
        return [c for c in self.calls() if c["argv"] != ["--version"]]

    def run_ok(self, *args, **env):
        p = self.huddle(*args, **env)
        self.assertEqual(p.returncode, 0, p.stderr)
        time.sleep(0.01)  # runs are ordered by when they started
        return p

    # bare command and task parsing

    def test_bare_huddle_prints_getting_started(self):
        p = self.huddle(cfg=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Agents found: claude", p.stdout)
        self.assertEqual(len(re.findall(r"^  huddle ", p.stdout, re.M)), 3)
        self.assertNotIn("usage:", p.stdout)

    def test_a_task_named_like_a_command_runs_after_double_dash(self):
        p = subprocess.run([sys.executable, "-m", "aihuddle", "run", "--config", str(self.cfg), "-p", "a", "--", "doctor"],
                           capture_output=True, text=True, env=self.env, cwd=self.work, stdin=subprocess.DEVNULL)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "<<a answer>>"), p.stderr)
        self.assertIn("TASK:\ndoctor", self.calls("a")[0]["prompt"])
        self.assertEqual(self.huddle("plain task", "-p", "b").stdout.strip(), "<<b answer>>")

    # doctor

    def test_doctor_lists_ready_and_missing_agents(self):
        p = self.huddle("doctor", "--json", ANTHROPIC_API_KEY="sk-test-not-real")
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)
        rows = {r["name"]: r for r in res["agents"]}
        self.assertEqual((rows["claude"]["status"], rows["a"]["status"], rows["codex"]["status"]), ("ready", "ready", "missing"))
        self.assertTrue(rows["claude"]["version"])
        self.assertIn("install", rows["codex"])
        self.assertEqual(res["api_keys_set"], ["ANTHROPIC_API_KEY"])
        self.assertEqual(self.prompts(), [])  # no prompt is sent without --probe
        text = self.huddle("doctor", ANTHROPIC_API_KEY="sk-test-not-real").stdout
        self.assertRegex(text, r"ready\s+claude")
        self.assertRegex(text, r"missing\s+codex")
        self.assertIn("--keep-api-keys", text)
        self.assertNotIn("sk-test-not-real", text)

    def test_doctor_probe_reports_which_agents_work(self):
        p = self.huddle("doctor", "--probe", "claude", "a", "b", "--json", FAKE_FAIL="b")
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {r["name"]: r for r in json.loads(p.stdout)["agents"]}
        self.assertEqual(set(rows), {"claude", "a", "b"})
        self.assertEqual([rows[n]["status"] for n in ("claude", "a", "b")], ["working", "working", "not working"])
        self.assertIn("exited 3", rows["b"]["probe"]["error"])
        self.assertTrue(all(c["prompt"] == "Reply with the word OK" for c in self.prompts()))
        self.assertIn("--tools", [c for c in self.prompts() if c["name"] == "claude"][0]["argv"])  # probes are read-only
        p = self.huddle("doctor", "--probe", "b", FAKE_FAIL="b")
        self.assertEqual(p.returncode, 1)
        self.assertRegex(p.stdout, r"not working\s+b")
        self.assertEqual(self.huddle("doctor", "zzz").returncode, 1)

    def test_doctor_fails_when_no_agent_is_installed(self):
        (self.bin / "claude").unlink()
        self.cfg.write_text("")
        p = self.huddle("doctor")
        self.assertEqual(p.returncode, 1)
        self.assertIn("0 of", p.stdout)

    # init

    def test_init_writes_a_config_that_loads_and_refuses_to_overwrite(self):
        p = self.huddle("init", cfg=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        path = self.work / "huddle.toml"
        cfg = load(str(path))
        # with one agent found, roster and default_plan are left commented out, so a CLI installed later joins
        self.assertEqual((cfg.roster, cfg.default_plan), ([], ""))
        text = path.read_text()
        self.assertIn('# roster = ["claude"]', text)
        self.assertIn('# default_plan = "solo"', text)
        for example in ("# [agents.", "# [roles]", "# [plans]"):
            self.assertIn(example, text)
        # the commented examples are valid too once uncommented
        path.write_text(re.sub(r"^# (?=\[|\w+ = )", "", text, flags=re.M))
        cfg = load(str(path))
        self.assertIn("deep", cfg.agents)
        self.assertIn("security", cfg.roles)
        self.assertIn("review", cfg.plans)
        self.assertEqual(self.huddle("init", cfg=False).returncode, 1)
        self.assertEqual(self.huddle("init", "--force", cfg=False).returncode, 0)
        self.assertEqual(self.huddle("init", "--global", cfg=False).returncode, 0)
        self.assertTrue((self.home / ".config/aihuddle/config.toml").is_file())
        # with two agents found, init pins them
        shutil.copy(FAKE, self.bin / "codex")
        (self.bin / "codex").chmod(0o755)
        self.assertEqual(self.huddle("init", "--force", cfg=False).returncode, 0)
        cfg = load(str(path))
        self.assertEqual((cfg.roster, cfg.default_plan), (["claude", "codex"], "panel"))

    # runs and show

    def test_runs_lists_newest_first_with_status(self):
        self.assertIn("No runs yet", self.huddle("runs").stdout)
        self.run_ok("first task\nmore lines", "-p", "a")
        self.assertEqual(self.huddle("second task", "-p", "b", FAKE_FAIL="b").returncode, 1)
        time.sleep(0.01)
        self.run_ok("third task", "-p", "a > b")
        rows = json.loads(self.huddle("runs", "--json").stdout)["runs"]
        self.assertEqual([r["task"] for r in rows], ["third task", "second task", "first task"])
        self.assertEqual([r["status"] for r in rows], ["done", "failed", "done"])
        self.assertEqual(rows[0]["plan"], "a:answer > b:improve")
        self.assertTrue(rows[0]["when"])
        text = self.huddle("runs", "--limit", "2").stdout.splitlines()
        self.assertIn("third task", text[0])
        self.assertIn("failed", text[1])
        self.assertIn("1 older", text[2])

    def test_show_prints_a_past_answer_again(self):
        self.run_ok("one", "-p", "a")
        self.run_ok("two", "-p", "a > b:review")
        self.assertEqual(self.huddle("show").stdout, "<<a answer>>\n\n---\nreview (b):\n\n<<b review>>\n")
        second, first = json.loads(self.huddle("runs", "--json").stdout)["runs"]
        same = len(os.path.commonprefix([first["id"], second["id"]]))
        for ref in (first["id"], first["run_dir"], first["id"][:same + 1]):
            self.assertEqual(self.huddle("show", ref).stdout.strip(), "<<a answer>>", ref)
        self.assertIn("matches 2 runs", self.huddle("show", first["id"][:same]).stderr)
        res = json.loads(self.huddle("show", "--json").stdout)
        self.assertEqual((res["task"], res["status"], [c["tag"] for c in res["calls"]]), ("two", "done", ["1.1-a-answer", "2.1-b-review"]))
        calls = self.huddle("show", "--calls").stdout
        self.assertIn("### 1.1-a-answer (a, answer)", calls)
        self.assertIn("### 2.1-b-review (b, review)", calls)
        p = self.huddle("show", "nope")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no run matches", p.stderr)

    def test_show_skips_unfinished_runs_by_default(self):
        self.run_ok("done one", "-p", "a")
        self.assertEqual(self.huddle("broken", "-p", "a > b", FAKE_FAIL="b").returncode, 1)
        self.assertEqual(json.loads(self.huddle("show", "--json").stdout)["task"], "done one")
        latest = json.loads(self.huddle("runs", "--json").stdout)["runs"][0]
        p = self.huddle("show", latest["id"])
        self.assertEqual(p.returncode, 1)
        self.assertIn("huddle resume", p.stderr)
        self.assertIn("1.1-a-answer", self.huddle("show", latest["id"], "--calls").stdout)

    # continue

    def test_continue_starts_a_new_run_with_the_earlier_answer(self):
        self.run_ok("ORIGINAL TASK", "-p", "b > a")
        first = json.loads(self.huddle("runs", "--json").stdout)["runs"][0]
        p = self.run_ok("continue", "FOLLOW UP", "--json")
        res = json.loads(p.stdout)
        self.assertEqual(res["plan"], "b:answer")  # solo with the earlier lead
        prompt = self.calls("b")[-1]["prompt"]
        for part in ("ORIGINAL TASK", "<<a improve>>", "FOLLOW UP"):
            self.assertIn(part, prompt)
        meta = json.loads((Path(res["run_dir"]) / "run.json").read_text())
        self.assertEqual(meta["continues"], first["run_dir"])
        # an explicit run and plan
        p = self.run_ok("continue", first["id"], "SECOND FOLLOW UP", "-p", "a > b", "--json")
        res = json.loads(p.stdout)
        self.assertEqual(res["plan"], "a:answer > b:improve")
        self.assertIn("<<a improve>>", self.calls("a")[-1]["prompt"])
        self.assertEqual(json.loads((Path(res["run_dir"]) / "run.json").read_text())["continues"], first["run_dir"])
        self.assertEqual(self.huddle("continue").returncode, 1)  # no follow-up


if __name__ == "__main__":
    unittest.main()
