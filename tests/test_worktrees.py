import unittest

from papercuts import worktrees

START = "This session is isolated in the worktree /r/my repo/.claude/worktrees/x, but this command's working directory "


class WorktreeTest(unittest.TestCase):
    def test_recovery_names_the_worktree(self):
        for rest in ("resolved to the shared checkout (/r/my repo). Refusing to run it there",
                     "(/r/my repo/.claude/worktrees/y) is in a different worktree (/r/my repo/.claude/worktrees/y)."):
            self.assertIn('path "/r/my repo/.claude/worktrees/x"', worktrees.recovery(START + rest))

    def test_other_errors(self):
        for other in (None, "", "Exit code 1\nls: no such file", START + "is fine"):
            self.assertIsNone(worktrees.recovery(other))


if __name__ == "__main__":
    unittest.main()
