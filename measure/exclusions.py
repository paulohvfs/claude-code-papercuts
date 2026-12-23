#!/usr/bin/env python3
"""Which shapes of a sandbox-excluded command really leave the Claude Code sandbox?

Runs the installed `claude` against fake_api.py in a throwaway project where `probe *` and `git *` are excluded, one
Bash call per shape, and prints whether each ran inside or outside the sandbox.

    python3 measure/exclusions.py [--show] [shape ...]   print where each shape ran
    python3 measure/exclusions.py --update               measure the table in results/ again and print what changed
    python3 measure/exclusions.py --add shape ...        measure these shapes and add them to that table
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_api import FakeApi  # noqa: E402

PROBE = """#!/bin/sh
# prints where it runs; reads its stdin only when asked, so that a pipe into it does not hang
if [ -n "$SANDBOX_RUNTIME" ]; then where=IN; else where=OUT; fi
if [ -e /proc/self/ns/mnt ]; then
  if [ "$(readlink /proc/self/ns/mnt)" = "$PROBE_HOST_NS" ]; then where=OUT; else where=IN; fi
fi
echo "PROBE-$where tmpdir=$TMPDIR"
echo "PROBE-$where tmpdir=$TMPDIR" >> "$PROBE_LOG"
exit 0
"""

TIMEOUT = """#!/bin/sh
# stands in for timeout where there is none, as on macOS 26: runs the command, without the limit
while :; do
  case "$1" in -s|-k) shift 2 ;; -*) shift ;; *) break ;; esac
done
shift
exec "$@"
"""

SHAPES = [line for line in r"""
probe
probe a b
probe 'a b' "c d"
probe "$HOME"
probe $HOME
probe *
probe a?c
probe {a,b}
probe ~/x
probe a &
probe a 2>&1
probe a >&2
probe a > out.txt
probe a >> out.txt
probe a > /dev/null
probe a 2>/dev/null
probe a 2>/dev/null >&2
probe a &> /dev/null
probe a < /dev/null
probe a <<< hi
probe a <<'EOF'\nx\nEOF
probe a | cat
probe a | probe b
probe a && probe b
probe a; probe b
probe a || probe b
probe a && echo ok
echo ok && probe a
probe a; echo ok
probe a\nprobe b
probe a\necho ok
probe a \\\n  b
# a comment\nprobe a
probe a # a comment
cd . && probe a
cd . ; probe a
pushd . && probe a
true && probe a
(probe a)
{ probe a; }
! probe a
if true; then probe a; fi
for i in 1; do probe a; done
while false; do :; done; probe a
probe $(echo a)
probe `echo a`
probe "$(echo a)"
probe '$(echo a)'
probe '`a`'
probe $((1+1))
probe '$((1+1))'
probe \$\(a\)
probe <(echo a)
probe 'a | b; c && d'
probe 'a > b'
probe "a > b"
probe a=b
probe =a
probe '=a'
probe =
FOO=1 probe a
FOO=1 BAR=2 probe a
PATH=$PATH probe a
AWS_PROFILE=x probe a
NODE_ENV=test probe a
RAILS_ENV=test probe a
LANG=C probe a
TZ=UTC probe a
NO_COLOR=1 probe a
FORCE_COLOR=0 probe a
RUST_LOG=debug probe a
GIT_PAGER=cat git where
DOCKER_HOST=x probe a
export FOO=1; probe a
FOO=1; probe a
LD_PRELOAD= probe a
env FOO=1 probe a
command probe a
builtin echo a
exec probe a
nohup probe a
time probe a
timeout 5 probe a
nice probe a
stdbuf -o0 probe a
echo x | xargs probe a
probe a | tee out.txt
probe a |& cat
echo a > in.txt; probe a
probe a 2>&1 | cat
probe a 2>&1 1>&2
probe a >&-
probe a 2>&1 && probe b 2>&1
probe a && git where
probe a & probe b
probe a;
 probe a
probe a -- | probe b | probe c
echo a
probe "a\nb"
probe a [x]
probe a $1
probe "${HOME}/x"
probe ${HOME:-x}
probe "${HOME:-x}"
probe $'a\tb'
probe a ; # tail
[ 1 = 1 ] && probe a
[[ 1 = 1 ]] && probe a
export FOO=1 && probe a
probe "$TMPDIR/x"
eval probe a
sudo -n probe a
bash -c 'probe a'
"$PROBE_BIN" a
$PROBE_BIN a
./bin/probe a
'probe' a
\probe a
P=probe; $P a
probe a --profile x
git where
git -C . where
git --no-pager where
git -c a.b=c where
git --git-dir=.git where
git --git-dir .git where
git -p where
git where > out.txt
git where -- a
git -P where
git --paginate where
git --bare where
git --literal-pathspecs where
git --no-optional-locks where
git --work-tree=. where
git --exec-path=/x where
git --namespace=x where
""".strip().split("\n")]


def settings():
    return {"sandbox": {"enabled": True, "failIfUnavailable": True, "excludedCommands": ["probe *", "git *"]},
            "permissions": {"allow": ["Bash"]}}


def make_project(base):
    project, home = os.path.join(base, "project"), os.path.join(base, "config")
    os.makedirs(os.path.join(project, "bin"))
    os.makedirs(home)
    probe = os.path.join(project, "bin", "probe")
    with open(probe, "w") as handle:
        handle.write(PROBE)
    os.chmod(probe, 0o755)
    if not shutil.which("timeout"):
        timeout = os.path.join(project, "bin", "timeout")
        with open(timeout, "w") as handle:
            handle.write(TIMEOUT)
        os.chmod(timeout, 0o755)
    for args in (["init", "-q"], ["config", "alias.where", "!" + probe]):
        subprocess.run(["git", "-C", project] + args, check=True)
    return project, home, probe


def environment(base, project, home, probe, url, log):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "SANDBOX_"))}
    env.update(ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="not-a-key", CLAUDE_CONFIG_DIR=home, PROBE_BIN=probe,
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1", PROBE_LOG=log,
               PATH=os.path.dirname(probe) + os.pathsep + os.environ["PATH"])
    if sys.platform == "darwin":
        env["SHELL"] = "/bin/zsh"   # what the table was measured with; Claude Code refuses some shapes in macOS's bash 3.2
    if os.path.exists("/proc/self/ns/mnt"):
        env["PROBE_HOST_NS"] = os.readlink("/proc/self/ns/mnt")
    return env


def run(claude, calls, extra_args=(), config=None, prepare=None, timeout=600):
    """Run the calls in one session: (FakeApi with the results, {call index: probe log lines}, claude's output)."""
    base = tempfile.mkdtemp(prefix="papercuts-measure-")
    project, home, probe = make_project(base)
    log, seen = os.path.join(base, "project", "probe.log"), {}

    def after(index):
        # a background or process-substitution probe may still be starting when the call returns
        for _ in range(10):
            if os.path.exists(log):
                break
            time.sleep(0.05)
        if os.path.exists(log):
            with open(log) as handle:
                seen[index] = handle.read()
            os.unlink(log)

    api = FakeApi(calls, after)
    try:
        if prepare:
            prepare(project)
        done = subprocess.run(
            [claude, "-p", "go", "--model", "claude-haiku-4-5", "--settings", json.dumps(config or settings()),
             "--output-format", "stream-json", "--verbose"] + list(extra_args),
            cwd=project, env=environment(base, project, home, probe, api.url, log), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        return api, seen, done.stdout.decode("utf-8", "replace")
    finally:
        api.close()
        shutil.rmtree(base, ignore_errors=True)


def where(text):
    inside, outside = "PROBE-IN" in text, "PROBE-OUT" in text
    return "mixed" if inside and outside else "inside" if inside else "outside" if outside else "?"


def measure(claude, shapes, jobs, excluded=None):
    """[{shape, where, text}] for the shapes, spread over `jobs` sessions that run at the same time."""
    rows = [None] * len(shapes)

    def session(start):
        picked = list(range(start, len(shapes), jobs))
        config = settings()
        config["sandbox"]["excludedCommands"] = excluded or config["sandbox"]["excludedCommands"]
        api, seen, output = run(claude, [("Bash", {"command": shapes[i], "description": "probe"}) for i in picked],
                                config=config)
        for index, i in enumerate(picked):
            text, failed = api.results.get(index, ("(not run) " + output[-2000:], True))
            rows[i] = {"shape": shapes[i], "where": where(seen.get(index, "")), "log": seen.get(index, ""),
                       "error": failed, "text": text, "extra": api.extras.get(index)}

    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        list(pool.map(session, range(min(jobs, len(shapes)))))
    return rows


def update(claude, version, jobs, added=(), excluded=None):
    """Measure every shape of this platform's table again, or only add shapes to it.

    The unit tests check the hook against the new table."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results",
                        "%s.json" % {"darwin": "macos"}.get(sys.platform, sys.platform))
    with open(path, encoding="utf-8") as handle:
        table = json.load(handle)
    groups = table["groups"]
    if added:
        excluded = excluded or settings()["sandbox"]["excludedCommands"]
        group = next((group for group in groups if group["excluded"] == excluded), None)
        if not group:
            group = {"excluded": excluded, "shapes": {}}
            table["groups"].append(group)
        group["shapes"].update({shape: group["shapes"].get(shape) for shape in added})
        groups = [{"excluded": excluded, "shapes": added}]
    print("%s -> %s" % (table["claude_code"], version))
    parts = []   # one session each
    for group in groups:
        shapes = list(group["shapes"])
        parts += [(group["excluded"], shapes[start:start + 50]) for start in range(0, len(shapes), 50)]
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        measured = list(pool.map(lambda part: measure(claude, part[1], 1, part[0]), parts))
    unknown = 0
    for (excluded, _), rows in zip(parts, measured):
        known = next(group["shapes"] for group in table["groups"] if group["excluded"] == excluded)
        for row in rows:
            before = known[row["shape"]]
            if row["where"] != before:
                unknown += row["where"] == "?"
                print("%s -> %s  %s  with %s" % (before or "new", row["where"], json.dumps(row["shape"]), excluded))
            known[row["shape"]] = row["where"]
    if unknown:
        raise SystemExit("%d shapes could not be measured; the table was not changed" % unknown)
    if not added:
        table["claude_code"] = version
    elif version != table["claude_code"]:
        raise SystemExit("the table is of another version: run --update first; the table was not changed")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(table, indent=1, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--jobs", type=int, default=3, help="sessions to run at the same time (default 3)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--update", action="store_true", help="measure the table of this platform again")
    parser.add_argument("--add", action="store_true", help="add the shapes to the table of this platform")
    parser.add_argument("--show", action="store_true", help="print the raw result of each call")
    parser.add_argument("--exclude", action="append", help="excludedCommands entry to use instead of `probe *`, `git *`")
    parser.add_argument("shapes", nargs="*", help="shapes to measure instead of the built-in list")
    options = parser.parse_args()
    shapes = [s.replace("\\n", "\n").replace("\\\\", "\\") for s in options.shapes or SHAPES]
    version = subprocess.run([options.claude, "--version"], capture_output=True, text=True).stdout.strip()
    if options.update or options.add:
        return update(options.claude, version.split(" ")[0], max(1, options.jobs), shapes if options.add else (), options.exclude)
    rows = measure(options.claude, shapes, max(1, options.jobs), options.exclude)
    if options.json:
        print(json.dumps({"version": version, "platform": sys.platform, "rows": rows}, indent=1))
        return
    print("%s on %s" % (version, sys.platform))
    for row in rows:
        print("%-8s %s" % (row["where"], json.dumps(row["shape"])[1:-1]))
        if options.show or row["where"] == "?":
            print("         | " + row["text"][:300].replace("\n", "\n         | "))


if __name__ == "__main__":
    main()
