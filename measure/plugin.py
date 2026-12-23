#!/usr/bin/env python3
"""Install the plugin in a throwaway configuration and check, in real sessions, that each hook does its job.

    python3 measure/plugin.py [--claude PATH] [--jobs N] [--show] [case ...]

The unit tests call the hook the way Claude Code is documented to. This runs Claude Code itself: the plugin comes from
this folder's marketplace, its options are set with `claude plugin install --config`, and no model is involved.
"""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exclusions  # noqa: E402
from fake_api import SUBAGENT, FakeApi  # noqa: E402
from sessions import Project, bash  # noqa: E402

REPOSITORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPOSITORY)
from papercuts import leftovers  # noqa: E402

FETCH = """#!/bin/sh
# stands for a command that needs to be outside the sandbox
if [ -e /proc/self/ns/mnt ] && [ "$(readlink /proc/self/ns/mnt)" = "$PROBE_HOST_NS" ]; then echo "fetched $*"; exit 0; fi
if [ ! -e /proc/self/ns/mnt ] && [ -z "$SANDBOX_RUNTIME" ]; then echo "fetched $*"; exit 0; fi
echo "connecting" >&2
echo "error: the service is not running" >&2
exit 7
"""


class Installed(Project):
    """A project whose Claude Code has the plugin, with the sandbox configured in the user's settings.json."""

    def __init__(self, claude, options=None, additional=False, linked_claude=False):
        super().__init__()
        self.claude = claude
        fetch = os.path.join(self.root, "bin", "fetch")
        with open(fetch, "w") as handle:
            handle.write(FETCH)
        os.chmod(fetch, 0o755)
        subprocess.run(["git", "-C", self.root, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm",
                        "fetch"], check=True)
        config = {"sandbox": {"enabled": True, "failIfUnavailable": True, "excludedCommands": ["fetch *"]},
                  "permissions": {"allow": ["Bash", "Agent", "EnterWorktree", "ExitWorktree"]}}
        if additional:
            config["permissions"]["additionalDirectories"] = [self.base]
        if linked_claude:
            os.makedirs(os.path.join(self.root, "shared"))
            os.symlink("shared", os.path.join(self.root, ".claude"))
        with open(os.path.join(self.home, "settings.json"), "w") as handle:
            json.dump(config, handle)
        arguments = [claude, "plugin", "install", "papercuts", "--marketplace", REPOSITORY]
        for name, value in (options or {}).items():
            arguments += ["--config", "%s=%s" % (name, value)]
        api = FakeApi([])
        done = subprocess.run(arguments, env=self.environment(api), cwd=self.root, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        api.close()
        if done.returncode:
            raise SystemExit("the plugin was not installed: " + done.stdout.decode("utf-8", "replace"))

    def environment(self, api):
        env = exclusions.environment(self.base, self.root, self.home, self.probe, api.url, os.devnull)
        env["PAPERCUTS_DEBUG"] = "1"
        return env

    def start(self, claude, api, extra=(), config=None):
        return subprocess.Popen(
            [claude, "-p", "go", "--model", "claude-haiku-4-5", "--output-format", "stream-json", "--verbose"] + list(extra),
            cwd=self.root, env=self.environment(api), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT)

    def play(self, calls, extra=(), in_subagent=False):
        """[(command or tool, all the text the model got back, failed)]"""
        if in_subagent:
            api = FakeApi(calls)
            output = self.session(self.claude, [SUBAGENT], extra, subagent=api)[1]
            api.close()
        else:
            api, output = self.session(self.claude, calls, extra)
        rows = []
        for index, (tool, given) in enumerate(calls):
            text, failed = api.results.get(index, ("(not run) " + output[-1500:], True))
            rows.append((given.get("command") or tool, "\n".join([text] + (api.extras.get(index) or [])), failed))
        return rows


NOTE = "sandbox.excludedCommands"


def explain(claude):
    """by default the call runs, and the explanation comes with its failure"""
    project = Installed(claude)
    try:
        rows = project.play([
            bash("fetch a"), bash("fetch a > out.txt"), bash("cd bin && fetch b"), bash("cd bin"), bash("fetch b"),
            bash("fetch a | cat; echo x509: certificate"), bash("grep nothing-here bin/none"), bash("fetch a && fetch b"),
            bash("cd %s" % project.base), bash("pwd")])
        return rows, [
            ("an excluded command alone leaves the sandbox, no note", "fetched a" in rows[0][1] and NOTE not in rows[0][1]),
            ("a redirection fails and is explained", rows[1][2] and NOTE in rows[1][1] and "> out.txt" in rows[1][1]),
            ("`cd` in the call fails and is explained", rows[2][2] and NOTE in rows[2][1] and "`cd`" in rows[2][1]),
            ("the form it suggests works", "fetched b" in rows[4][1] and not rows[4][2]),
            ("a failure hidden by a pipe is explained", not rows[5][2] and NOTE in rows[5][1]),
            ("a failure of another command gets no note", rows[6][2] and NOTE not in rows[6][1]),
            ("`a && b`, both excluded, gets no note", "fetched b" in rows[7][1] and NOTE not in rows[7][1]),
            ("as the note says, a `cd` out of the project does not carry over", rows[9][1].startswith(project.root))]
    finally:
        project.remove()


def subagent(claude):
    """in a subagent a `cd` does not carry over, so the explanation does not suggest it"""
    project = Installed(claude)
    try:
        rows = project.play([bash("cd bin && fetch a"), bash("cd bin"), bash("pwd"), bash("fetch a")], in_subagent=True)
        return rows, [
            ("`cd` in the call fails and is explained", rows[0][2] and NOTE in rows[0][1] and "in a subagent" in rows[0][1]),
            ("a `cd` in an earlier call does not carry over", rows[2][1].split("\n")[0].strip() == project.root),
            ("an excluded command alone leaves the sandbox", "fetched a" in rows[3][1])]
    finally:
        project.remove()


def refuse(claude):
    """exclusion_hint=refuse stops the call before it runs"""
    project = Installed(claude, {"exclusion_hint": "refuse"})
    try:
        rows = project.play([bash("touch ran; fetch a"), bash("ls ran"), bash("fetch a"), bash("echo plain > out.txt"),
                             bash("touch asked; command fetch a"), bash("ls asked")])
        return rows, [
            ("the call is refused", rows[0][2] and "would run inside" in rows[0][1]),
            ("and did not run", rows[1][2]),
            ("the plain form goes through", "fetched a" in rows[2][1]),
            ("a call without excluded commands goes through", not rows[3][2]),
            ("`command` keeps the call in the sandbox, and it is not refused",
             rows[4][2] and "ran inside the sandbox" in rows[4][1] and not rows[5][2])]
    finally:
        project.remove()


def off(claude):
    """every option turned off: no hook says anything"""
    project = Installed(claude, {"exclusion_hint": "off", "worktree_hint": "false", "leftover_cleanup": "false"},
                        additional=True)
    try:
        rows = project.play([bash("fetch a > out.txt"), bash("cd %s && pwd" % project.root), bash("pwd")],
                            ["--worktree", "probe"])
        return rows, [
            ("a call that stays in the sandbox gets no note", rows[0][2] and NOTE not in rows[0][1]),
            ("the session is locked, and nothing says how to get out", rows[2][2] and "EnterWorktree" not in rows[2][1])]
    finally:
        project.remove()


ENTER = [("ToolSearch", {"query": "select:EnterWorktree,ExitWorktree", "max_results": 2}),
         ("EnterWorktree", {"name": "probe"})]


def recovery(claude, start, target):
    """a locked session is told how to unlock itself, and that works"""
    project = Installed(claude, additional=True)
    path = os.path.join(project.root, ".claude", "worktrees", "probe")
    other = os.path.join(project.root, ".claude", "worktrees", "other")
    subprocess.run(["git", "-C", project.root, "worktree", "add", "-q", other], check=True)
    back = [("EnterWorktree", {"path": path}), bash("echo first; pwd"), ("ExitWorktree", {"action": "keep"}),
            ("EnterWorktree", {"path": path}), bash("echo second; pwd")]
    try:
        before = ENTER if start == "tool" else ENTER[:1]
        folder = project.root if target == "main" else other
        rows = project.play(before + [bash("cd %s && pwd" % folder), bash("pwd")] + back,
                            [] if start == "tool" else ["--worktree", "probe"])
        moved, locked, rest = rows[len(before)], rows[len(before) + 1], rows[len(before) + 2:]
        return rows, [
            ("the `cd` is not refused", not moved[2]),
            ("the session is locked", locked[2]),
            ("the way out is given, with the path", "call the EnterWorktree tool" in locked[1] and path in locked[1]),
            ("EnterWorktree alone unlocks it", not rest[1][2]),
            ("ExitWorktree and EnterWorktree unlock it", not rest[4][2] and path in rest[4][1])]
    finally:
        project.remove()


def wait_for(path, process):
    for _ in range(600):
        if os.path.exists(path) or process.poll() is not None:
            break
        time.sleep(0.05)
    time.sleep(0.5)


def killed_session(project, folder=None):
    """What a session killed in the middle of a command leaves in the project, made to look a minute old."""
    api = FakeApi([bash("echo x > started; sleep 41.%d" % os.getpid())])
    process = project.start(project.claude, api, *([["--worktree", folder]] if folder else []))
    root = os.path.join(project.root, ".claude", "worktrees", folder) if folder else project.root
    wait_for(os.path.join(root, "started"), process)
    process.send_signal(signal.SIGKILL)
    process.communicate()
    api.close()
    subprocess.run(["pkill", "-f", "sleep 41.%d" % os.getpid()])
    time.sleep(1)
    left = placeholders(project)
    for path in left:
        os.utime(path, (time.time() - 60,) * 2)
    return left


def placeholders(project):
    found = []
    for folder, _, files in os.walk(project.root):
        found += [os.path.join(folder, name) for name in files
                  if leftovers.is_placeholder(os.path.join(folder, name), time.time() + 60)]
    return sorted(found)


def cleanup(claude):
    """Linux: the next session removes what a killed one left, in the project and in a worktree"""
    project = Installed(claude)
    try:
        closed = threading.Event()   # another session, open before the one that is killed and waiting for its next command
        api = FakeApi([bash("echo x > open")], after=lambda index: closed.wait(60))
        open_session = project.start(claude, api)
        wait_for(os.path.join(project.root, "open"), open_session)
        left = killed_session(project)
        beside = project.session(claude, [bash("echo a")])[1]
        kept = placeholders(project)
        closed.set()
        open_session.communicate()
        api.close()
        output = project.session(claude, [bash("echo a")])[1]
        after = placeholders(project)
        rows = [("killed session", "\n".join(left), False), ("kept", "%d of %d" % (len(kept), len(left)), False),
                ("beside", beside[:1500], False), ("next session", output[:1500], False),
                ("still there", "\n".join(after), False)]
        checks = [("the killed session left files behind", len(left) > 3),
                  ("with another session open they stay, and the user is told", kept == left and "so they stay" in beside),
                  ("the next session removed all of them", not after),
                  ("and said so", "papercuts: removed" in output)]
        left = killed_session(project, "probe")
        project.session(claude, [bash("echo a")], ["--worktree", "probe"])
        after = placeholders(project)
        rows += [("killed worktree session", "\n".join(left), False), ("still there", "\n".join(after), False)]
        return rows, checks + [("a killed worktree session left files behind", len(left) > 3),
                               ("the next one in that worktree removed all of them", not after)]
    finally:
        project.remove()


def live(claude, sessions_seen, linked_claude=False):
    """Linux: a cleanup that never stops takes nothing from the sandboxes that are running

    sessions_seen=False hides the open sessions from it, so that only the look at the mounts is left. A call can then fail
    to start: its sandbox has found an old leftover and not mounted it yet. That is counted, not checked."""
    project = Installed(claude, {"leftover_cleanup": "false"}, linked_claude=linked_claude)
    guarded = os.path.join(project.root, ".claude", "settings.json")
    ended = os.path.join(project.root, "ended")
    cleaner = ("import json, sys, time; sys.path.insert(0, %r); from papercuts import leftovers\n" % REPOSITORY
               + ("" if sessions_seen else "leftovers.other_sessions = set\n")
               + "while True:\n for path in leftovers.clean(%r)[0]: print(json.dumps([path, time.time()]), flush=True)"
               % project.root)
    # it tries to write when the file is older than MINIMUM_AGE: only the look at the mounts protects it by then
    write = ("sleep %d; rm -f .claude/settings.json; echo broken > .claude/settings.json; echo wrote=$?; "
             "date +%%s.%%N > ended" % (leftovers.MINIMUM_AGE + 3))
    process = subprocess.Popen([sys.executable, "-c", cleaner], stdout=subprocess.PIPE)
    try:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            long = pool.submit(project.play, [bash(write)])
            # it goes on after the long one, whose files are then old, unmounted, and about to be used again
            short = pool.submit(project.play, [bash("sleep 0.5; echo %d" % i) for i in range(36)])
            rows, others = long.result(), short.result()
        process.kill()
        removed = [json.loads(line) for line in process.communicate()[0].decode().splitlines()]
        with open(ended) as handle:
            end = float(handle.read())
        broken, early = [row for row in others if row[2]], [path for path, when in removed if when < end]
        failed = "%d of %d calls of the other session failed to start" % (len(broken), len(others))
        checks = [("a protected file stays protected", "wrote=1" in rows[0][1] and not os.path.exists(guarded)),
                  ("nothing was removed while its sandbox was running", not early)]
        if sessions_seen:
            checks += [("nothing was removed while a session was open (%d)" % len(removed), not removed), (failed, not broken)]
        else:
            checks += [(failed + " (not a check)", True)]
        return rows + broken[:5], checks
    finally:
        process.kill()
        project.remove()


CASES = {"explain": explain, "subagent": subagent, "refuse": refuse, "off": off,
         "recovery-tool": lambda claude: recovery(claude, "tool", "main"),
         "recovery-flag": lambda claude: recovery(claude, "flag", "main"),
         "recovery-other": lambda claude: recovery(claude, "flag", "other")}
if sys.platform.startswith("linux"):
    CASES.update({"cleanup": cleanup, "live": lambda claude: live(claude, True),
                  "live-mounts": lambda claude: live(claude, False, linked_claude=True)})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--show", action="store_true", help="print what the model got back from each call")
    parser.add_argument("cases", nargs="*", metavar="case", help="one of: " + ", ".join(CASES))
    options = parser.parse_args()
    claude, failed = shutil.which(options.claude), 0
    with concurrent.futures.ThreadPoolExecutor(options.jobs) as pool:
        names = options.cases or list(CASES)
        for name, (rows, checks) in zip(names, pool.map(lambda name: CASES[name](claude), names)):
            print("== " + name)
            for what, passed in checks:
                failed += not passed
                print("   %s %s" % ("ok    " if passed else "FAILED", what))
            if options.show or not all(passed for _, passed in checks):
                for command, text, error in rows:
                    text = re.sub(r"<system-reminder>(?:(?!hook additional context).)*?</system-reminder>\s*", "", text, flags=re.S)
                    print("   > %s%s" % (command, "  (error)" if error else ""))
                    print("     | " + text.strip()[:900].replace("\n", "\n     | "))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
