#!/usr/bin/env python3
"""Reproduce the failures that depend on whole sessions rather than on the shape of one command.

    python3 measure/sessions.py leftovers          what the Linux sandbox leaves in the project after a session ends
    python3 measure/sessions.py race [--sessions N] sessions sharing one folder: how many sandboxed calls fail to start
    python3 measure/sessions.py worktree           a `cd` to the main checkout from a worktree session
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exclusions  # noqa: E402
from fake_api import FakeApi  # noqa: E402


def bash(command, **extra):
    return ("Bash", dict(command=command, description="measure", **extra))


class Project:
    """A throwaway git repository with its own Claude Code configuration folder."""

    def __init__(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="papercuts-measure-"))
        self.root, self.home, self.probe = exclusions.make_project(self.base)
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", self.root, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.root] + identity + ["commit", "-qm", "start"], check=True)

    def start(self, claude, api, extra=(), config=None):
        env = exclusions.environment(self.base, self.root, self.home, self.probe, api.url, os.devnull)
        return subprocess.Popen(
            [claude, "-p", "go", "--model", "claude-haiku-4-5", "--settings",
             json.dumps(config or exclusions.settings()), "--output-format", "stream-json", "--verbose"] + list(extra),
            cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def session(self, claude, calls, extra=(), config=None, subagent=None):
        api = FakeApi(calls, subagent=subagent)
        process = self.start(claude, api, extra, config)
        output = process.communicate(timeout=300)[0].decode("utf-8", "replace")
        api.close()
        return api, output

    def leftovers(self):
        """Empty files and folders in the project that its first commit does not have."""
        found = []
        for folder, folders, files in os.walk(self.root):
            if folder.startswith(os.path.join(self.root, ".git", "")) or folder == os.path.join(self.root, ".git"):
                folders[:] = []
                files = [f for f in files if f.endswith(".lock")]
            for name in files:
                path = os.path.join(folder, name)
                if not os.path.islink(path) and os.path.getsize(path) == 0:
                    found.append("%s (%o)" % (os.path.relpath(path, self.root), os.stat(path).st_mode & 0o777))
            for name in folders:
                path = os.path.join(folder, name)
                if name != ".git" and not os.path.islink(path) and not os.listdir(path):
                    found.append("%s/ (%o)" % (os.path.relpath(path, self.root), os.stat(path).st_mode & 0o777))
        return sorted(found)

    def remove(self):
        if os.path.isdir("/proc"):   # a killed session leaves the socat helpers of its sandbox running
            for pid in filter(str.isdigit, os.listdir("/proc")):
                try:
                    if os.readlink("/proc/%s/cwd" % pid).startswith(self.base):
                        os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    pass
        shutil.rmtree(self.base, ignore_errors=True)


def leftovers(options):
    def ended(name, more, background, stop):
        project, lines = Project(), []
        mark = "41.%d%d" % (os.getpid(), abs(hash(name)) % 1000)   # so that only this case's command is stopped
        calls = [bash("echo x > started; sleep " + mark, **({"run_in_background": True} if background else {}))] + more
        try:
            api = FakeApi(calls)
            process = project.start(options.claude, api)
            if stop:
                marker = os.path.join(project.root, "started")
                for _ in range(600):
                    if os.path.exists(marker) or process.poll() is not None:
                        break
                    time.sleep(0.05)
                time.sleep(0.5)
                lines.append("while running: %d placeholders" % len(project.leftovers()))
                process.send_signal(stop)
            process.communicate(timeout=120)
            api.close()
            time.sleep(1)
            lines.append("after it ended: %s" % (project.leftovers() or "nothing left"))
            project.session(options.claude, [bash("echo a"), bash("echo b")])
            lines.append("after one more session: %s" % (project.leftovers() or "nothing left"))
            return name, lines
        finally:
            subprocess.run(["pkill", "-f", "sleep " + mark])
            project.remove()

    cases = [("exit with a background command running", [bash("echo b")], True, None),
             ("SIGTERM during a command", [], False, signal.SIGTERM),
             ("SIGHUP during a command", [], False, signal.SIGHUP),
             ("SIGKILL during a command", [], False, signal.SIGKILL),
             ("SIGKILL with a background command running", [bash("sleep 3")], True, signal.SIGKILL)]
    with concurrent.futures.ThreadPoolExecutor(options.jobs) as pool:
        for name, lines in pool.map(lambda case: ended(*case), cases):
            print("== " + name)
            for line in lines:
                print("   " + line)


def race(options):
    project = Project()
    try:
        calls = [bash("echo %d" % i) for i in range(options.calls)]
        with concurrent.futures.ThreadPoolExecutor(options.sessions) as pool:
            done = list(pool.map(lambda _: project.session(options.claude, calls), range(options.sessions)))
        texts = [text for api, _ in done for text, _ in api.results.values()]
        failed = [t for t in texts if "bwrap:" in t]
        print("%d sessions, %d calls: %d failed to start" % (options.sessions, len(texts), len(failed)))
        for text in sorted({t.split("<system-reminder>")[0].strip().replace(project.root, "<project>") for t in failed})[:5]:
            print("   " + text[:300])
        print("   left behind: %s" % (project.leftovers() or "nothing"))
    finally:
        project.remove()


def worktree(options):
    def attempt(name, extra, before, sandbox, added=False):
        project = Project()
        try:
            config = exclusions.settings()
            config["sandbox"]["enabled"] = sandbox
            if added:   # as with a projects folder in permissions.additionalDirectories
                config["permissions"]["additionalDirectories"] = [project.base]
            api, output = project.session(options.claude, before + [
                bash("pwd"), bash("cd %s && pwd" % project.root), bash("pwd"), bash("cd %s/bin && pwd" % project.root),
                bash("pwd"), bash("echo still alive")], extra, config)
            return name, [(api.calls[i][1].get("command") or api.calls[i][0],
                           api.results.get(i, ("(not run) " + output[-600:], True))) for i in range(len(api.calls))], project
        finally:
            project.remove()

    enter = [("ToolSearch", {"query": "select:EnterWorktree", "max_results": 1}), ("EnterWorktree", {"name": "probe"})]
    cases = [("--worktree", ["--worktree", "probe"], [], False), ("EnterWorktree", ["--allowedTools", "EnterWorktree"], enter, False),
             ("EnterWorktree, repo inside an additional directory", ["--allowedTools", "EnterWorktree"], enter, False, True),
             ("--worktree, repo inside an additional directory", ["--worktree", "probe"], [], False, True),
             ("EnterWorktree, additional directory, sandbox on", ["--allowedTools", "EnterWorktree"], enter, True, True)]
    with concurrent.futures.ThreadPoolExecutor(options.jobs) as pool:
        for name, rows, project in pool.map(lambda case: attempt(*case), cases):
            print("== " + name)
            for command, (text, failed) in rows:
                shown = text.split("<system-reminder>")[0].strip().replace(project.root, "<repo>").replace("\n", " / ")
                print("   %-34s %s %s" % (command.replace(project.root, "<repo>"), "FAILED" if failed else "ok    ", shown[:400]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["leftovers", "race", "worktree"])
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--sessions", type=int, default=3)
    parser.add_argument("--calls", type=int, default=30)
    options = parser.parse_args()
    {"leftovers": leftovers, "race": race, "worktree": worktree}[options.what](options)


if __name__ == "__main__":
    main()
