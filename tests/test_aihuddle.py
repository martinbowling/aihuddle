"""End-to-end tests: the real CLI, driving stand-in agent executables."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).resolve().parent / "fake_agent.py"

from aihuddle.plan import PlanError, parse, parse_leads, render  # noqa: E402


class PlanTests(unittest.TestCase):
    R = ["a", "b", "c"]

    def test_any_order_and_default_roles(self):
        self.assertEqual(render(parse("c > a+b > c", self.R)), "c:answer > a:improve + b:improve > c:final")

    def test_selectors_counts_and_formations(self):
        self.assertEqual(render(parse("all*2 > others:review > @5:final", self.R)),
                         "a:answer*2 + b:answer*2 + c:answer*2 > b:review + c:review > b:final")
        self.assertEqual(render(parse("gauntlet", ["a"])), "a:answer > a:attack + a:break > a:rewrite > a:retest")
        self.assertEqual(render(parse("mine", self.R, plans={"mine": "b > a"})), "b:answer > a:improve")

    def test_errors(self):
        for bad in ("zed", "a:nope", "a >", "a*9", "@0"):
            with self.assertRaises(PlanError, msg=bad):
                parse(bad, self.R)

    def test_leads(self):
        self.assertEqual(len(parse_leads('sure:\n[{"lead": "x", "where": "y"}, 3]')), 1)
        self.assertEqual(parse_leads("- look here\n- and there")[1]["where"], "and there")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name in ("claude",):
            shutil.copy(FAKE, self.bin / name)
            (self.bin / name).chmod(0o755)
        self.log = self.tmp / "log.jsonl"
        py, fake = json.dumps(sys.executable), json.dumps(str(FAKE))
        (self.tmp / "cfg.toml").write_text(
            "".join(f'[agents.{n}]\ncommand = [{py}, {fake}, "--name", "{n}"]\nread_args = ["--read-only"]\nwrite_args = ["--can-write"]\n' for n in "abc")
            + f'[agents.arg]\ncommand = [{py}, {fake}, "--name", "arg", "--arg", "{{prompt}}"]\nreadonly_ok = true\n'
            + '[agents.boss]\ncli = "claude"\nmodel = "big"\ninstructions = "Be the boss."\n'
            + '[roles]\nsecurity = "Look for security holes."\n')
        self.env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(self.log),
                    "AIHUDDLE_HOME": str(self.tmp / "home"), "AIHUDDLE_RETRY_DELAY": "0", "PYTHONPATH": str(ROOT)}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def huddle(self, *args, **env):
        p = subprocess.run([sys.executable, "-m", "aihuddle", *args, "--config", str(self.tmp / "cfg.toml")],
                           capture_output=True, text=True, env={**self.env, **env}, cwd=self.tmp, stdin=subprocess.DEVNULL)
        return p

    def calls(self, name=None):
        rows = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if name in (None, r["name"])]

    def test_runs_in_the_order_given_and_passes_work_along(self):
        p = self.huddle("the task", "-p", "c > a+b > c:final", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)  # stdout is exactly one JSON object
        self.assertEqual([c["tag"] for c in res["calls"]], ["1.1-c-answer", "2.1-a-improve", "2.2-b-improve", "3.1-c-final"])
        self.assertEqual(res["finals"][0]["text"], "<<c final>>")
        order = [c["name"] for c in self.calls()]
        self.assertEqual((order[0], sorted(order[1:3]), order[3]), ("c", ["a", "b"], "c"))
        a_prompt, last = self.calls("a")[0]["prompt"], self.calls("c")[1]["prompt"]
        self.assertIn("the task", a_prompt)
        self.assertIn("<<c answer>>", a_prompt)
        self.assertIn("<<a improve>>", last)
        self.assertIn("<<b improve>>", last)
        self.assertIn("read-only", last)
        self.assertTrue((Path(res["run_dir"]) / "report.md").is_file())

    def test_plain_output_is_only_the_answer(self):
        p = self.huddle("the task", "-p", "a > b")
        self.assertEqual(p.stdout.strip(), "<<b improve>>")
        self.assertIn("[done]", p.stderr)

    def test_default_roster_is_every_installed_agent_and_default_plan_is_panel(self):
        p = self.huddle("t", "--dry-run", "--json")
        plan = json.loads(p.stdout)
        self.assertEqual(plan["agents"], ["claude", "a", "b", "c", "arg", "boss"])
        self.assertTrue(plan["plan"].endswith("> claude:final > claude:note"))

    def test_same_agent_later_resumes_its_session_and_gets_only_new_work(self):
        p = self.huddle("ZEBRA", "-p", "boss > a:attack > boss:rewrite > claude:note", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        first, second, oneoff = self.calls("claude")
        self.assertNotIn("--resume", first["argv"])
        self.assertNotIn("--no-session-persistence", first["argv"])
        self.assertEqual(first["argv"][first["argv"].index("--model") + 1], "big")
        self.assertIn("Be the boss.", first["prompt"])
        self.assertEqual(second["argv"][second["argv"].index("--resume") + 1], "sess-1")
        self.assertIn("<<a attack>>", second["prompt"])
        self.assertIn("ZEBRA", first["prompt"])
        self.assertNotIn("ZEBRA", second["prompt"])  # the task is already in the session
        self.assertNotIn("<<claude answer>>", second["prompt"])
        self.assertIn("--no-session-persistence", oneoff["argv"])  # never used again
        self.assertIn("<<claude rewrite>>", oneoff["prompt"])
        self.assertEqual(json.loads(p.stdout)["notes"][0]["role"], "note")

    def test_failed_run_resumes_without_repeating_finished_calls(self):
        p = self.huddle("t", "-p", "a > b > c", FAKE_FAIL="b")
        self.assertEqual(p.returncode, 1)
        self.assertIn("huddle resume", p.stderr)
        self.assertEqual(len(self.calls("b")), 2)  # one retry
        p = self.huddle("resume")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), "<<c improve>>")
        self.assertEqual(len(self.calls("a")), 1)
        self.assertIn("[saved] 1.1-a-answer", p.stderr)

    def test_one_member_failing_does_not_sink_the_step(self):
        p = self.huddle("t", "-p", "a+b > c", "--json", FAKE_FAIL="b")
        res = json.loads(p.stdout)
        self.assertEqual((p.returncode, res["errors"][0]["agent"], res["finals"][0]["agent"]), (0, "b", "c"))

    def test_plan_stops_when_every_attacker_passes(self):
        p = self.huddle("t", "-p", "a > b:attack + c:break > a:rewrite", "--json", FAKE_PASS="1")
        res = json.loads(p.stdout)
        self.assertEqual(res["finals"][0]["text"], "<<a answer>>")
        self.assertIn("skipped", res["stopped_early"])
        self.assertEqual(len(self.calls("a")), 1)

    def test_scouts_fan_out_over_planned_leads(self):
        p = self.huddle("t", "-p", "a:plan > b:scout + c:scout > a:final", "--json")
        res = json.loads(p.stdout)
        self.assertEqual([c["agent"] for c in res["calls"] if c["role"] == "scout"], ["b", "c", "b"])
        self.assertIn("place 3", self.calls("b")[1]["prompt"])
        self.assertIn("<<c scout>>", self.calls("a")[1]["prompt"])

    def test_only_build_roles_get_write_access_and_only_with_the_flag(self):
        p = self.huddle("t", "-p", "a:build > b:attack")
        self.assertEqual(p.returncode, 1)
        self.assertIn("--write", p.stderr)
        p = self.huddle("t", "-p", "a:build > b:attack", "--write")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("--can-write", self.calls("a")[0]["argv"])
        self.assertNotIn("--can-write", self.calls("b")[0]["argv"])
        self.assertIn("read-only", self.calls("b")[0]["prompt"])

    def test_oversized_prompt_for_an_argv_agent_goes_through_a_file(self):
        (self.tmp / "big.txt").write_text("x" * 150_000)
        p = self.huddle("-f", "big.txt", "-p", "arg")
        self.assertEqual(p.returncode, 0, p.stderr)
        sent = self.calls("arg")[0]["prompt"]
        self.assertLess(len(sent), 1000)
        self.assertIn("instructions are in the file", sent)

    def test_custom_role_and_listing(self):
        self.assertTrue(self.huddle("t", "-p", "a > b:security").stdout.startswith("<<a answer>>\n\n---\nsecurity (b):"))
        self.assertIn("Look for security holes.", self.calls("b")[0]["prompt"])
        agents = {x["name"]: x for x in json.loads(self.huddle("agents", "--json").stdout)["agents"]}
        self.assertTrue(agents["boss"]["available"] and agents["boss"]["sessions"])
        self.assertFalse(agents["codex"]["available"] and shutil.which("codex") is None)


if __name__ == "__main__":
    unittest.main()
