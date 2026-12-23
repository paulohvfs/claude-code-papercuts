"""A session locked out of its worktree by a `cd` (anthropics/claude-code#101160).

A session in <repo>/.claude/worktrees/<name> may not run commands in the main checkout or in another worktree. A `cd` there
is undone after the call, unless the folder is inside an additional working directory: then it persists, and every later
Bash call is refused, `pwd` and the `cd` back included. The refusal does not say how to get out.
"""
import re

LOCKED = re.compile(r"This session is isolated in the worktree (.+?), but this command's working directory "
                    r"(?:resolved to the shared checkout|\(.+?\) is in a different worktree)", re.S)


def recovery(error):
    """How to unlock a session that is already locked, or None when the error is another one."""
    found = LOCKED.search(error or "")
    if not found:
        return None
    return ("No Bash command can undo this, not even `cd`. To unlock the session, call the EnterWorktree tool with "
            "path \"%s\" (load it with ToolSearch if needed). If it refuses because the session is already in a "
            "worktree, call ExitWorktree with action \"keep\" first. Nothing in the worktree is lost. To run something in "
            "the other folder without moving there, use a subshell, `(cd … && …)`, or `git -C`." % found.group(1))
