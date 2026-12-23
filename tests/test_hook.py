"""The hook as Claude Code runs it: a process that gets the event on stdin."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCKED = ("This session is isolated in the worktree /r/.claude/worktrees/x, but this command's working directory resolved "
          "to the shared checkout (/r).")


class HookTest(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="papercuts-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.config, self.project = os.path.join(self.base, "config"), os.path.join(self.base, "project")
        tools = os.path.join(self.base, "bin")
        for path in (self.config, os.path.join(self.project, ".claude"), tools):
            os.makedirs(path)
        for name in ("bwrap", "socat"):   # on Linux the sandbox counts as off without them
            if not shutil.which(name):
                with open(os.path.join(tools, name), "w") as handle:
                    handle.write("#!/bin/sh\n")
                os.chmod(os.path.join(tools, name), 0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        self.env.update(CLAUDE_CONFIG_DIR=self.config, CLAUDE_PROJECT_DIR=self.project, PAPERCUTS_DEBUG="1",
                        PATH=os.environ["PATH"] + os.pathsep + tools)
        self.settings(self.config, {"sandbox": {"enabled": True, "excludedCommands": ["docker *"]}})

    def settings(self, folder, data, name="settings.json"):
        with open(os.path.join(folder, name), "w") as handle:
            json.dump(data, handle)

    def run_hook(self, event, text="docker ps", cwd=None, options=None, tool_input=None, **fields):
        payload = dict(fields, hook_event_name=event, tool_name="Bash", cwd=cwd or self.project,
                       tool_input=dict(tool_input or {}, command=text))
        env = dict(self.env, **{"CLAUDE_PLUGIN_OPTION_" + k.upper(): v for k, v in (options or {}).items()})
        done = subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "run.py")], input=json.dumps(payload).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else None

    def failed(self, text, error="Exit code 1\npermission denied", **fields):
        return self.run_hook("PostToolUseFailure", text, error=error, **fields)

    def test_explains_a_failure_and_never_refuses_by_default(self):
        self.assertIsNone(self.run_hook("PreToolUse", "docker ps | head"))
        self.assertIn("`head`", self.failed("docker ps | head")["additionalContext"])
        self.assertIsNone(self.failed("docker ps"))
        self.assertIsNone(self.failed("docker ps | grep x", error="Exit code 1"))
        self.assertIsNone(self.failed("docker ps | head", is_interrupt=True))
        self.assertIsNone(self.failed("docker ps | head", tool_input={"dangerouslyDisableSandbox": True}))

    def test_a_subagent_gets_its_own_advice(self):
        self.assertIn("carries over only", self.failed("cd x && docker ps")["additionalContext"])
        self.assertIn("in a subagent", self.failed("cd x && docker ps", agent_id="a1")["additionalContext"])
        answer = self.run_hook("PreToolUse", "cd x && docker ps", options={"exclusion_hint": "refuse"}, agent_id="a1")
        self.assertIn("in a subagent", answer["permissionDecisionReason"])

    def test_explains_a_failure_hidden_by_a_pipe(self):
        hidden = {"stdout": "", "stderr": "Cannot connect to the Docker daemon"}
        self.assertIsNotNone(self.run_hook("PostToolUse", "docker ps | head", tool_response=hidden))
        self.assertIsNone(self.run_hook("PostToolUse", "docker ps | head", tool_response={"stdout": "a", "stderr": ""}))
        self.assertIsNone(self.run_hook("PostToolUse", "docker ps", tool_response=hidden))
        self.assertIsNone(self.run_hook("PostToolUse", "docker ps | head", tool_response="text"))

    def test_refuses_when_asked_to(self):
        refuse = {"exclusion_hint": "refuse"}
        answer = self.run_hook("PreToolUse", "docker ps | head", options=refuse)
        self.assertEqual(answer["permissionDecision"], "deny")
        self.assertEqual(self.run_hook("PreToolUse", 'docker cp "$TMPDIR/x" a:/', options=refuse)["permissionDecision"], "deny")
        self.assertIsNone(self.run_hook("PreToolUse", "docker ps", options=refuse))
        for text in ("command docker ps", "./bin/docker ps", "command -v docker"):
            self.assertIsNone(self.run_hook("PreToolUse", text, options=refuse), text)
        self.assertIn("through `command`", self.failed("command docker ps", options=refuse)["additionalContext"])
        self.assertIsNone(self.run_hook("PreToolUse", "docker ps | head", options=refuse,
                                        tool_input={"dangerouslyDisableSandbox": True}))

    def test_off(self):
        self.assertIsNone(self.failed("docker ps | head", options={"exclusion_hint": "off"}))

    def test_tmpdir_note_comes_with_a_success_too(self):
        answer = self.run_hook("PostToolUse", 'docker cp "$TMPDIR/x" a:/', tool_response={"stdout": "", "stderr": ""})
        self.assertIn("/tmp/claude-", answer["additionalContext"])

    def test_settings_of_the_project_count_and_can_turn_the_sandbox_off(self):
        project = os.path.join(self.project, ".claude")
        self.settings(project, {"sandbox": {"excludedCommands": ["gh *"]}})
        self.assertIsNotNone(self.failed("gh pr list | head"))
        self.settings(project, {"sandbox": {"enabled": False}}, "settings.local.json")
        self.assertIsNone(self.failed("docker ps | head"))

    def test_broken_settings_are_no_settings(self):
        for text in ("{", "[]", '{"sandbox": 1}', '{"sandbox": {"enabled": "yes", "excludedCommands": "x"}}'):
            with open(os.path.join(self.config, "settings.json"), "w") as handle:
                handle.write(text)
            self.assertIsNone(self.failed("docker ps | head"))

    def test_env_scrub_makes_claude_code_ignore_the_list(self):
        self.env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = "1"
        self.assertIsNone(self.failed("docker ps | head"))

    def test_a_byte_order_mark_does_not_hide_a_file(self):
        path = os.path.join(self.project, ".claude", "settings.json")
        with open(path, "w", encoding="utf-8-sig") as handle:
            json.dump({"sandbox": {"enabled": False}}, handle)
        self.assertIsNone(self.failed("docker ps | head"))

    def test_local_settings_come_from_the_main_checkout(self):
        git = ["git", "-C", self.project, "-c", "user.name=t", "-c", "user.email=t@example.com"]
        worktree, sub = os.path.join(self.base, "linked"), os.path.join(self.project, "sub")
        os.makedirs(sub)
        subprocess.run(["git", "init", "-q", self.project], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "start"], check=True)
        subprocess.run(git + ["worktree", "add", "-q", worktree], check=True)
        for folder in (worktree, sub):
            self.env["CLAUDE_PROJECT_DIR"] = folder
            self.settings(os.path.join(self.project, ".claude"), {}, "settings.local.json")
            self.assertIsNotNone(self.failed("docker ps | head"))
            self.settings(os.path.join(self.project, ".claude"), {"sandbox": {"enabled": False}}, "settings.local.json")
            self.assertIsNone(self.failed("docker ps | head"))

    def test_worktree(self):
        self.assertIn("EnterWorktree", self.failed("pwd", error=LOCKED)["additionalContext"])
        self.assertIsNone(self.failed("pwd", error=LOCKED, options={"worktree_hint": "false"}))
        self.assertIsNone(self.failed("pwd", error=LOCKED, agent_id="a1"))   # a subagent cannot unlock the session

    def test_other_tools_and_odd_input(self):
        for payload in ({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {}},
                        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": None},
                        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": 3}}, {}):
            done = subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "run.py")], input=json.dumps(payload).encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))


if __name__ == "__main__":
    unittest.main()
