"""Empty read-only files that the Linux sandbox leaves in a project (anthropics/claude-code#81602).

To protect a path that does not exist, the sandbox creates an empty file there and mounts over it. Claude Code removes
these after each command, but a session killed with SIGKILL (out of memory, `kill -9`, a closed container) leaves them
behind, and later sessions keep them. They clutter `git status`, `.git/config.lock` makes every `git config` and
`git push -u` fail, and an empty settings.local.json stops Claude Code from saving a permission.

Removing one that is in use is worse than leaving it: the mount goes away with the file, inside the sandbox too, and the
command that is running there can write what it was kept from. So a file goes only when all of this holds: a known name,
empty, mode 0444, owned by this user, older than MINIMUM_AGE, not tracked by git, not mounted in any sandbox, and no other
Claude Code session open that would mount it for its next command.
"""
import os
import stat
import subprocess
import sys
import time

from papercuts import repository

IN_FOLDER = (".bash_profile", ".bashrc", ".gitconfig", ".gitmodules", ".idea", ".mcp.json", ".profile", ".ripgreprc",
             ".vscode", ".zprofile", ".zshrc")
IN_CLAUDE = (".cc-writes", "agents", "commands", "hooks", "launch.json", "loop.md", "output-styles", "routines",
             "scheduled_tasks.json", "settings.json", "settings.local.json", "skills", "workflows")
IN_GIT = ("config.lock",)
MINIMUM_AGE = 15   # seconds: a sandbox that is starting creates the file a moment before it mounts it


def is_placeholder(path, now):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o444 and info.st_size == 0
            and info.st_uid == os.getuid() and now - info.st_mtime >= MINIMUM_AGE)


def places(folder):
    """{folder: names}, without symlinks: where the sandbox of a session started in this folder puts its files."""
    found = {}
    for path, names in ((folder, IN_FOLDER), (os.path.join(folder, ".claude"), IN_CLAUDE),
                        (repository.find(folder)[1], IN_GIT)):
        if path and os.path.isdir(path):
            found[os.path.realpath(path)] = names
    return found


def untracked(folder, names):
    """The names git does not track in this folder. None of them when git cannot say."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}   # set inside a git hook
    try:
        done = subprocess.run(["git", "-C", folder, "ls-files", "-z", "--"] + names, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode:
        return [] if repository.find(folder)[0] else names
    return [name for name in names if name not in os.fsdecode(done.stdout).split("\0")]


def unescape(field):
    """mountinfo writes space, tab, newline and backslash as \\ooo."""
    parts = field.split("\\")
    return parts[0] + "".join(chr(int(part[:3], 8)) + part[3:] for part in parts[1:])


def processes(proc):
    for pid in os.listdir(proc):
        if pid.isdigit():
            yield pid, os.path.join(proc, pid)


def program(process):
    try:
        with open(os.path.join(process, "comm")) as handle:
            return handle.read().strip()
    except OSError:
        return ""


def mounted(paths, proc="/proc"):
    """Which of these files are mounted over in a sandbox. All of them when a sandbox cannot be looked into.

    A sandbox may know the file by another path, so the folders are compared by device and inode."""
    wanted, found, seen = {}, set(), set()
    for path in paths:
        info = os.stat(os.path.dirname(path))
        wanted.setdefault(os.path.basename(path), {})[(info.st_dev, info.st_ino)] = path
    for _, process in processes(proc):
        try:
            namespace = os.readlink(os.path.join(process, "ns", "mnt"))
            if namespace in seen:
                continue
            with open(os.path.join(process, "mountinfo"), encoding="utf-8", errors="surrogateescape") as handle:
                points = [unescape(line.split(" ")[4]) for line in handle]
            for folder, name in map(os.path.split, points):
                if name in wanted:
                    info = os.stat(os.path.join(process, "root") + folder)
                    found.add(wanted[name].get((info.st_dev, info.st_ino)))
            seen.add(namespace)
        except OSError:
            # it ended, belongs to someone else, or is a sandbox of ours that hides itself
            try:
                if program(process) == "bwrap" and os.stat(process).st_uid == os.getuid():
                    return set(paths)
            except OSError:
                pass
    return found - {None}


def other_sessions(proc="/proc"):
    """The folders where the other Claude Code sessions of this user were started."""
    own, pid = None, str(os.getpid())
    while own is None and pid not in ("0", "1", ""):
        if program(os.path.join(proc, pid)) == "claude":
            own = pid
        try:
            with open(os.path.join(proc, pid, "stat"), encoding="utf-8", errors="replace") as handle:
                pid = handle.read().rpartition(")")[2].split()[1]
        except (OSError, IndexError):
            pid = ""
    folders = set()
    for pid, process in processes(proc):
        if pid != own and program(process) == "claude":
            try:
                folders.add(os.readlink(os.path.join(process, "cwd")))
            except OSError:
                pass   # it ended, or belongs to someone else
    return folders


def clean(folder):
    """(removed, kept): the leftovers of sessions started in this folder. kept: another session is open there."""
    if not sys.platform.startswith("linux") or os.path.realpath(folder) in ("/", os.path.realpath(os.path.expanduser("~"))):
        return [], []
    now, found = time.time(), []
    for place, names in places(folder).items():
        here = [name for name in names if is_placeholder(os.path.join(place, name), now)]
        if here and names is not IN_GIT:
            here = untracked(place, here)
        found += [os.path.join(place, name) for name in here]
    if not found:
        return [], []
    in_use = mounted(found)
    found = [path for path in found if path not in in_use]
    busy = {place for other in other_sessions() for place in places(other)}
    removed, kept = [], [path for path in found if os.path.dirname(path) in busy]
    for path in found:
        if path not in kept and is_placeholder(path, now):
            try:
                os.unlink(path)
                removed.append(path)
            except OSError:
                pass
    return removed, kept
