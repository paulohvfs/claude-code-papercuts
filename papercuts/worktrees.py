"""A `cd` that locks a session isolated in a worktree (anthropics/claude-code#101160).

A session in <repo>/.claude/worktrees/<name> may not run commands in the main checkout. A `cd` there is undone after the
call, unless the checkout is inside an additional working directory: then it persists, and every later Bash call is
refused, `pwd` and the `cd` back included. The refusal does not say how to get out.
"""
import os
import re

from papercuts import shell

MARK = "/.claude/worktrees/"
LOCKED = re.compile(r"This session is isolated in the worktree (.+?), but this command's working directory resolved to "
                    r"the shared checkout")


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def final_directory(text, cwd):
    """Where the call leaves the shell, or None when that is not certain."""
    try:
        line = shell.parse(text)
    except ValueError:
        return None
    if line.control:
        return None
    directory = cwd
    for command in line.commands:
        words = [word.text for word in command.words]
        if not words or words[0] not in ("cd", "pushd", "popd") or command.depth or command.nested:
            continue
        piped = "|" in (command.before, command.after) or "|&" in (command.before, command.after) or command.after == "&"
        if words[0] == "popd" or piped or len(words) != 2 or words[1].startswith("-"):
            return None
        target = command.words[1]
        if "$" in target.live or "`" in target.live or re.search(r"[*?\[\0]", target.bare) and target.text != target.raw.strip("'\""):
            return None
        path = os.path.expanduser(target.text) if target.bare.startswith("~") else target.text
        directory = os.path.normpath(os.path.join(directory, path))
    return directory


def refusal(text, cwd, additional):
    """Why the call must not run, or None. additional: the additional working directories of the session."""
    real = os.path.realpath(cwd)
    if MARK not in real + "/" or not re.search(r"\b(?:cd|pushd)\b", text):
        return None
    root, rest = (real + "/").split(MARK, 1)
    name = rest.split("/", 1)[0]
    worktree = os.path.join(root + MARK, name)
    target = final_directory(text, real) if name else None
    if not target:
        return None
    target = os.path.realpath(target)
    if not inside(target, root) or inside(target, worktree) or not any(inside(target, path) for path in additional):
        return None
    return ("This session is isolated in %s. Leaving the shell in %s would lock it: every later Bash call would be "
            "refused, even `pwd` or a `cd` back. Use a subshell, `(cd %s && …)`, an absolute path or `git -C`."
            % (worktree, target, target))


def recovery(error):
    """How to unlock a session that is already locked, or None when the error is another one."""
    found = LOCKED.search(error or "")
    if not found:
        return None
    return ("No Bash command can undo this, not even `cd`. To unlock the session, call the EnterWorktree tool with "
            "path \"%s\" (load it with ToolSearch if needed). If it refuses because the session is already in a "
            "worktree, call ExitWorktree with action \"keep\" first. Nothing in the worktree is lost." % found.group(1))
