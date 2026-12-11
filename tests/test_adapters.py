"""Adapter tests: the argv each built-in adapter builds, and how it reads each CLI's output. No real CLIs run."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aihuddle import agents as A  # noqa: E402
from aihuddle.agents import Agent, AgentError  # noqa: E402


def agent(cli, **kw):
    return Agent(cli, cli, f"/bin/{cli}", **kw)


def build(cli, prompt="do it", session=None, keep=False, write=False, **kw):
    return A.ADAPTERS[cli](agent(cli, **kw), prompt, session, keep, write)


def proc(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


def jl(*events):
    return "\n".join(json.dumps(e) for e in events) + "\n"


def after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


class AdapterCase(unittest.TestCase):
    cli = ""

    def assertFails(self, parse, p, *words):
        with self.assertRaises(AgentError) as cm:
            parse(p)
        for w in words:
            self.assertIn(w, str(cm.exception))


class ClaudeTests(AdapterCase):
    def test_argv(self):
        c = build("claude")
        self.assertEqual(c.cmd[:4], ["/bin/claude", "-p", "--output-format", "json"])
        self.assertEqual(after(c.cmd, "--tools"), A.CLAUDE_READ)
        self.assertIn("--no-session-persistence", c.cmd)
        self.assertEqual(c.stdin, "do it")
        w = build("claude", write=True, model="opus", effort="high", session="s1").cmd
        self.assertEqual(after(w, "--permission-mode"), "acceptEdits")
        self.assertEqual((after(w, "--model"), after(w, "--effort"), after(w, "--resume")), ("opus", "high", "s1"))
        self.assertNotIn("--no-session-persistence", build("claude", keep=True).cmd)

    def test_parse(self):
        parse = build("claude").parse
        out = parse(proc(json.dumps({"type": "result", "is_error": False, "result": "hi", "session_id": "s9", "usage": {"x": 1}})))
        self.assertEqual((out["text"], out["session"], out["usage"]), ("hi", "s9", {"x": 1}))
        self.assertFails(parse, proc(json.dumps({"is_error": True, "result": "bad"})), "bad")
        self.assertFails(parse, proc("", "nope", 1), "nope")


class CodexTests(AdapterCase):
    def test_new_turn(self):
        c = build("codex")
        self.assertEqual(c.cmd[:2], ["/bin/codex", "exec"])
        self.assertEqual(after(c.cmd, "--sandbox"), "read-only")
        self.assertIn("--ephemeral", c.cmd)
        self.assertIn("--skip-git-repo-check", c.cmd)
        self.assertIn('web_search="live"', c.cmd)
        self.assertEqual((c.cmd[-1], c.stdin), ("-", "do it"))
        w = build("codex", write=True, keep=True, model="gpt-x", effort="high").cmd
        self.assertEqual(after(w, "--sandbox"), "workspace-write")
        self.assertNotIn("--ephemeral", w)
        self.assertEqual(after(w, "-m"), "gpt-x")
        self.assertIn('model_reasoning_effort="high"', w)

    def test_resume_keeps_the_sandbox(self):
        r = build("codex", session="th-1").cmd
        self.assertEqual(r[:3], ["/bin/codex", "exec", "resume"])
        self.assertNotIn("--sandbox", r)
        self.assertNotIn("-s", r)
        self.assertNotIn("--ephemeral", r)
        self.assertIn('sandbox_mode="read-only"', r)
        self.assertEqual(r[-2:], ["th-1", "-"])
        self.assertIn('sandbox_mode="workspace-write"', build("codex", session="th-1", write=True).cmd)

    def test_parse(self):
        parse = build("codex").parse
        out = parse(proc(jl({"type": "thread.started", "thread_id": "th-1"},
                            {"type": "item.completed", "item": {"type": "agent_message", "text": "thinking", "phase": "commentary"}},
                            {"type": "item.completed", "item": {"type": "agent_message", "text": "final"}},
                            {"type": "turn.completed", "usage": {"input_tokens": 3}})))
        self.assertEqual((out["text"], out["session"], out["usage"]), ("final", "th-1", {"input_tokens": 3}))
        self.assertFails(parse, proc(jl({"type": "turn.failed", "error": {"message": "quota hit"}}), rc=1), "quota hit")
        self.assertFails(parse, proc("", "WARNING: x\nError: Not logged in. Run `codex login`\nStack backtrace:", 1), "Error: Not logged in")


class GeminiTests(AdapterCase):
    def test_argv(self):
        c = build("gemini")
        self.assertIn("--skip-trust", c.cmd)
        self.assertEqual((after(c.cmd, "-o"), after(c.cmd, "--approval-mode")), ("json", "plan"))
        self.assertEqual((c.cmd[-2:], c.stdin), (["-p", "do it"], None))
        w = build("gemini", write=True, model="gemini-3", effort="high", session="uuid-1").cmd
        self.assertEqual(after(w, "--approval-mode"), "yolo")
        self.assertNotIn("--yolo", w)
        self.assertEqual((after(w, "-m"), after(w, "--resume")), ("gemini-3", "uuid-1"))
        self.assertNotIn("high", w)  # no effort flag
        self.assertEqual(build("gemini", prompt="-x").cmd[-1], " -x")

    def test_parse(self):
        parse = build("gemini").parse
        out = parse(proc(json.dumps({"session_id": "u1", "response": "hello", "stats": {"t": 1}}, indent=2)))
        self.assertEqual((out["text"], out["session"], out["usage"]), ("hello", "u1", {"t": 1}))
        err = json.dumps({"session_id": "u1", "error": {"type": "Error", "message": "Please set an Auth method", "code": 41}}, indent=2)
        self.assertFails(parse, proc("", err, 41), "Please set an Auth method")
        self.assertFails(parse, proc(json.dumps({"session_id": "u", "error": {"message": "in-run"}}), "", 1), "in-run")


class QwenTests(AdapterCase):
    def test_argv(self):
        c = build("qwen")
        self.assertEqual((after(c.cmd, "-o"), after(c.cmd, "--approval-mode")), ("json", "plan"))
        self.assertEqual((c.cmd[-1], c.stdin), ("do it", None))
        self.assertNotIn("-p", c.cmd)
        w = build("qwen", write=True, model="qwen3", effort="high", session="sid").cmd
        self.assertEqual((after(w, "--approval-mode"), after(w, "-m"), after(w, "--resume")), ("yolo", "qwen3", "sid"))

    def test_parse(self):
        parse = build("qwen").parse
        ok = [{"type": "system", "subtype": "session_start", "session_id": "q1"},
              {"type": "assistant", "message": {"content": [{"type": "text", "text": "hey"}]}},
              {"type": "result", "subtype": "success", "session_id": "q1", "is_error": False, "result": "hey", "usage": {"a": 1}}]
        out = parse(proc(json.dumps(ok)))
        self.assertEqual((out["text"], out["session"], out["usage"]), ("hey", "q1", {"a": 1}))
        bad = [{"type": "result", "subtype": "error_during_execution", "is_error": True, "error": {"message": "No auth type is selected."}}]
        self.assertFails(parse, proc(json.dumps(bad), "", 1), "No auth type")
        self.assertFails(parse, proc("", "crashed", 1), "crashed")


class CopilotTests(AdapterCase):
    def test_argv(self):
        c = build("copilot")
        self.assertEqual(after(c.cmd, "--output-format"), "json")
        self.assertIn("--deny-tool=write", c.cmd)
        self.assertFalse({"--allow-all-tools", "--allow-all", "--yolo"} & set(c.cmd))
        self.assertEqual((c.cmd[-2:], c.stdin), (["-p", "do it"], None))
        w = build("copilot", write=True, model="gpt-5", effort="high", session="abc").cmd
        self.assertIn("--allow-all-tools", w)
        self.assertNotIn("--deny-tool=write", w)
        self.assertEqual((after(w, "--model"), after(w, "--reasoning-effort")), ("gpt-5", "high"))
        self.assertIn("--resume=abc", w)

    def test_parse(self):
        parse = build("copilot").parse
        out = parse(proc(jl({"type": "assistant.message", "data": {"messageId": "1", "content": "main answer"}},
                            {"type": "assistant.message", "agentId": "sub", "data": {"content": "sub-agent chatter"}},
                            {"type": "result", "sessionId": "c-1", "exitCode": 0, "usage": {"premiumRequests": 1}})))
        self.assertEqual((out["text"], out["session"], out["usage"]), ("main answer", "c-1", {"premiumRequests": 1}))
        self.assertFails(parse, proc(jl({"type": "result", "sessionId": "c", "exitCode": 1}),
                                     "Error: No authentication information found.", 1), "No authentication")


class OpencodeTests(AdapterCase):
    def test_argv_and_env(self):
        c = build("opencode")
        self.assertEqual(c.cmd[:4], ["/bin/opencode", "run", "--format", "json"])
        self.assertEqual(after(c.cmd, "--agent"), "plan")
        self.assertNotIn("--auto", c.cmd)
        self.assertEqual(c.stdin, "do it")
        perm = json.loads(c.env["OPENCODE_PERMISSION"])
        self.assertEqual((perm["edit"], perm["bash"]), ("deny", "deny"))
        w = build("opencode", write=True, model="openai/gpt-5", effort="high", session="ses_1")
        self.assertEqual((after(w.cmd, "--agent"), after(w.cmd, "-m"), after(w.cmd, "--variant"), after(w.cmd, "--session")),
                         ("build", "openai/gpt-5", "high", "ses_1"))
        self.assertIn("--auto", w.cmd)
        self.assertIsNone(w.env["OPENCODE_PERMISSION"])

    def test_parse(self):
        parse = build("opencode").parse
        out = parse(proc(jl({"type": "step_start", "sessionID": "ses_1", "part": {}},
                            {"type": "text", "sessionID": "ses_1", "part": {"text": "looking"}},
                            {"type": "step_start", "sessionID": "ses_1", "part": {}},
                            {"type": "text", "sessionID": "ses_1", "part": {"text": "the answer"}},
                            {"type": "step_finish", "sessionID": "ses_1", "part": {}})))
        self.assertEqual((out["text"], out["session"]), ("the answer", "ses_1"))
        err = jl({"type": "error", "sessionID": "s", "error": {"name": "APIError", "data": {"message": "token invalid"}}})
        self.assertFails(parse, proc(err, "", 1), "token invalid")


class DroidTests(AdapterCase):
    def test_argv(self):
        c = build("droid")
        self.assertEqual(c.cmd[:4], ["/bin/droid", "exec", "-o", "json"])
        self.assertNotIn("--auto", c.cmd)
        self.assertNotIn("--skip-permissions-unsafe", c.cmd)
        self.assertEqual((c.cmd[-1], c.stdin), ("do it", None))
        w = build("droid", write=True, model="m1", effort="high", session="d1").cmd
        self.assertEqual((after(w, "--auto"), after(w, "-m"), after(w, "-r"), after(w, "-s")), ("low", "m1", "high", "d1"))

    def test_parse(self):
        parse = build("droid").parse
        out = parse(proc(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "d1"})))
        self.assertEqual((out["text"], out["session"]), ("ok", "d1"))
        self.assertFails(parse, proc(json.dumps({"type": "result", "is_error": True, "result": "denied"}), "", 1), "denied")


class GooseTests(AdapterCase):
    def test_argv_and_env(self):
        c = build("goose")
        self.assertEqual(c.cmd[:5], ["/bin/goose", "run", "-q", "--output-format", "json"])
        self.assertIn("--no-session", c.cmd)
        self.assertEqual((c.cmd[-2:], c.stdin, c.env["GOOSE_MODE"]), (["-t", "do it"], None, "chat"))
        k = build("goose", keep=True, model="m").cmd
        self.assertTrue(after(k, "--name").startswith("aihuddle-"))
        self.assertNotIn("--resume", k)
        self.assertEqual(after(k, "--model"), "m")
        r = build("goose", session="aihuddle-x", write=True, effort="high")
        self.assertEqual(after(r.cmd, "--name"), "aihuddle-x")
        self.assertIn("--resume", r.cmd)
        self.assertNotIn("high", r.cmd)
        self.assertEqual(r.env["GOOSE_MODE"], "auto")

    def test_parse(self):
        c = build("goose", keep=True)
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "q"}]},
                             {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "toolRequest"}, {"type": "text", "text": "b"}]}],
                "metadata": {"total_tokens": 7, "status": "completed"}}
        out = c.parse(proc(json.dumps(body, indent=2)))
        self.assertEqual((out["text"], out["session"]), ("ab", after(c.cmd, "--name")))
        self.assertFails(c.parse, proc("", "error: No provider configured. Run 'goose configure' first.", 1), "No provider")


class AmpTests(AdapterCase):
    def test_argv(self):
        c = build("amp")
        self.assertNotIn("--dangerously-allow-all", c.cmd)
        self.assertIn("--stream-json", c.cmd)
        self.assertEqual((c.cmd[-2:], c.stdin), (["-x", "do it"], None))
        w = build("amp", write=True, model="openai/x", effort="high").cmd
        self.assertIn("--dangerously-allow-all", w)
        self.assertEqual((after(w, "--model"), after(w, "--effort")), ("openai/x", "high"))
        r = build("amp", session="T-1", model="openai/x").cmd
        self.assertEqual(r[:4], ["/bin/amp", "threads", "continue", "T-1"])
        self.assertNotIn("--model", r)

    def test_parse(self):
        parse = build("amp").parse
        out = parse(proc(jl({"type": "system", "session_id": "T-9"},
                            {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}},
                            {"type": "result", "result": "done", "is_error": False, "session_id": "T-9"})))
        self.assertEqual((out["text"], out["session"]), ("done", "T-9"))
        self.assertEqual(parse(proc("plain reply\n"))["text"], "plain reply")
        self.assertFails(parse, proc(jl({"type": "result", "is_error": True, "result": "tool refused"})), "tool refused")
        self.assertFails(parse, proc("", "Not logged in. Run 'amp login' to authenticate.", 1), "Not logged in")


class CrushTests(AdapterCase):
    def test_argv(self):
        c = build("crush")
        self.assertEqual(c.cmd, ["/bin/crush", "run", "-q"])
        self.assertEqual(c.stdin, "do it")
        w = build("crush", write=True, model="m", effort="high", session="ignored").cmd
        self.assertEqual((after(w, "-m"), after(w, "--reasoning-effort")), ("m", "high"))
        self.assertIn("-y", w)
        self.assertNotIn("ignored", w)

    def test_parse(self):
        parse = build("crush").parse
        self.assertEqual(parse(proc("answer\n"))["text"], "answer")
        self.assertIsNone(parse(proc("answer\n"))["session"])
        self.assertFails(parse, proc("", "no provider", 1), "no provider")


class CursorTests(AdapterCase):
    def test_argv(self):
        c = build("cursor-agent")
        self.assertEqual(c.cmd[:4], ["/bin/cursor-agent", "-p", "--output-format", "json"])
        self.assertNotIn("--force", c.cmd)
        self.assertEqual((c.cmd[-1], c.stdin), ("do it", None))
        w = build("cursor-agent", write=True, model="m", effort="high", session="x").cmd
        self.assertIn("--force", w)
        self.assertEqual(after(w, "--model"), "m")
        self.assertNotIn("x", w)

    def test_parse(self):
        parse = build("cursor-agent").parse
        out = parse(proc(json.dumps({"type": "result", "is_error": False, "result": "r", "session_id": "c"})))
        self.assertEqual((out["text"], out["session"]), ("r", None))
        self.assertFails(parse, proc(json.dumps({"is_error": True, "result": "bad"}), "", 1), "bad")


class AgyTests(AdapterCase):
    def test_argv(self):
        c = build("agy")
        self.assertIn("--sandbox", c.cmd)
        self.assertNotIn("--disable-slash-commands", c.cmd)
        self.assertEqual((c.cmd[-1], c.stdin), ("--print=do it", None))
        w = build("agy", write=True, model="Gemini 3.1 Pro (High)", effort="high", session="conv-1").cmd
        self.assertIn("--dangerously-skip-permissions", w)
        self.assertNotIn("--sandbox", w)
        self.assertEqual((after(w, "--model"), after(w, "--conversation")), ("Gemini 3.1 Pro (High)", "conv-1"))

    def test_parse(self):
        parse = build("agy").parse
        out = parse(proc(json.dumps({"conversation_id": "conv-1", "status": "SUCCESS", "response": "yo", "usage": {}})))
        self.assertEqual((out["text"], out["session"]), ("yo", "conv-1"))
        self.assertFails(parse, proc(json.dumps({"status": "FAILED", "response": ""})), "FAILED")
        self.assertFails(parse, proc(""), "terminal")
        self.assertEqual(parse(proc("plain text\n"))["text"], "plain text")


class AgentTableTests(unittest.TestCase):
    def test_every_builtin_has_an_adapter_install_hint_and_confidence(self):
        for name, ag in A.builtin_agents().items():
            d = ag.describe()
            self.assertIn(ag.cli, A.ADAPTERS, name)
            self.assertTrue(d["install"], name)
            self.assertIn(d["confidence"], ("verified", "unverified"), name)
        roster = A.builtin_agents()
        self.assertEqual([n for n, a in roster.items() if a.confidence == "unverified"], ["cursor-agent", "agy"])
        self.assertFalse(roster["agy"].readonly_ok or roster["cursor-agent"].readonly_ok or roster["amp"].readonly_ok)
        self.assertTrue(roster["codex"].sessions and roster["gemini"].sessions and roster["qwen"].sessions)
        self.assertFalse(roster["crush"].sessions or roster["cursor-agent"].sessions)

    def test_session_adapters_return_the_session(self):
        for cli in A.SESSION_CLIS:
            self.assertTrue(agent(cli).sessions)
        self.assertFalse(agent("generic").sessions)

    def test_api_keys_hidden_unless_kept(self):
        tmp = Path(tempfile.mkdtemp())
        script = tmp / "envdump"
        script.write_text(f"#!{sys.executable}\nimport json, os\nprint(json.dumps(dict(os.environ)))\n")
        script.chmod(0o755)
        a = Agent("dump", "generic", str(script), command=[str(script)])
        keys = {"CODEX_API_KEY": "x", "OPENAI_API_KEY": "x", "DASHSCOPE_API_KEY": "x", "COPILOT_PROVIDER_API_KEY": "x", "HOME_OK": "y"}
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update(keys)
        try:
            seen = json.loads(A.invoke(a, "p")["text"])
            self.assertEqual({k for k in keys if k in seen}, {"HOME_OK"})
            seen = json.loads(A.invoke(a, "p", keep_api_keys=True)["text"])
            self.assertTrue(set(keys) <= set(seen))
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_renamed_builtin_keeps_its_hint(self):
        base = A.builtin_agents()
        mine = A.custom_agent("fast-codex", {"cli": "codex", "model": "m"}, base)
        self.assertEqual((mine.install, mine.confidence, mine.source), (base["codex"].install, "verified", "config"))


if __name__ == "__main__":
    unittest.main()
