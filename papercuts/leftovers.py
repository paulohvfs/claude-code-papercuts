"""Empty read-only files that the Linux sandbox leaves in a project (anthropics/claude-code#81602).

To protect a path that does not exist, the sandbox creates an empty file there and mounts over it. Claude Code removes
these after each command, but a session killed with SIGKILL (out of memory, `kill -9`, a closed container) leaves them
behind, and later sessions keep them. They clutter `git status`, `.git/config.lock` makes every `git config` and
`git push -u` fail, and an empty settings.local.json stops Claude Code from saving a permission.

A file is removed only when all of this holds: a known name, empty, mode 0444, owned by this user, older than
MINIMUM_AGE, not tracked by git, and not mounted in any sandbox that is still running.

One gap is left. A sandbox that another session is starting right now may have found an old leftover and not mounted it
yet; if the file goes away in between, that one call fails with "bwrap: Can't get type of source". With the cleanup
running in a loop it was 1 call in 72 (measure/plugin.py live). It runs once per session start, and only acts when there
are leftovers.
"""
import os
import stat
import subprocess
import sys
import time

NAMES = (
    ".bash_profile", ".bashrc", ".gitconfig", ".gitmodules", ".idea", ".mcp.json", ".profile", ".ripgreprc", ".vscode",
    ".zprofile", ".zshrc",
    ".claude/agents", ".claude/commands", ".claude/hooks", ".claude/launch.json", ".claude/loop.md",
    ".claude/output-styles", ".claude/routines", ".claude/scheduled_tasks.json", ".claude/settings.json",
    ".claude/settings.local.json", ".claude/skills", ".claude/workflows",
)
MINIMUM_AGE = 15   # seconds: a sandbox that is starting creates the file a moment before it mounts it


def is_placeholder(path, now):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o444 and info.st_size == 0
            and info.st_uid == os.getuid() and now - info.st_mtime >= MINIMUM_AGE)


def git(folder, *arguments):
    """Output of a git command, "" when it fails, None when git could not run."""
    try:
        done = subprocess.run(["git", "-C", folder] + list(arguments), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return os.fsdecode(done.stdout) if done.returncode == 0 else ""


def unescape(field):
    """mountinfo writes space, tab, newline and backslash as \\ooo."""
    parts = field.split("\\")
    return parts[0] + "".join(chr(int(part[:3], 8)) + part[3:] for part in parts[1:])


def mount_points(proc="/proc"):
    """Every mount point of every process of this user, or None when a sandbox cannot be looked into."""
    points, seen = set(), set()
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        folder = os.path.join(proc, pid)
        try:
            namespace = os.readlink(os.path.join(folder, "ns", "mnt"))
            if namespace in seen:
                continue
            with open(os.path.join(folder, "mountinfo"), encoding="utf-8", errors="surrogateescape") as handle:
                points.update(unescape(line.split(" ")[4]) for line in handle)
            seen.add(namespace)
        except FileNotFoundError:
            continue   # the process ended
        except OSError:
            if is_own_sandbox(folder):
                return None
    return points


def is_own_sandbox(folder):
    try:
        with open(os.path.join(folder, "comm")) as handle:
            return handle.read().strip() == "bwrap" and os.stat(folder).st_uid == os.getuid()
    except OSError:
        return False


def clean(folders):
    """Remove the leftovers in these folders and return their paths."""
    if not sys.platform.startswith("linux"):
        return []
    home, now, found = os.path.realpath(os.path.expanduser("~")), time.time(), []
    for folder in dict.fromkeys(os.path.realpath(folder) for folder in folders):
        if folder in ("/", home) or not os.path.isdir(folder):
            continue
        here = [name for name in NAMES if is_placeholder(os.path.join(folder, name), now)]
        if here:
            tracked = git(folder, "ls-files", "-z", "--", *here)
            if tracked is None:
                continue
            found += [os.path.join(folder, name) for name in here if name not in tracked.split("\0")]
        common = (git(folder, "rev-parse", "--git-common-dir") or "").strip()
        lock = os.path.join(folder, common, "config.lock")
        if common and is_placeholder(lock, now):
            found.append(os.path.realpath(lock))
    found = list(dict.fromkeys(found))
    mounted = mount_points() if found else set()
    removed = []
    for path in found if mounted is not None else []:
        if path not in mounted and is_placeholder(path, now):
            try:
                os.unlink(path)
                removed.append(path)
            except OSError:
                pass
    return removed
