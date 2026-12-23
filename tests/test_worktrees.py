import os
import tempfile
import unittest

from papercuts import worktrees


class WorktreeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.base = os.path.realpath(cls.folder.name)
        cls.root = os.path.join(cls.base, "my repo")
        cls.worktree = os.path.join(cls.root, ".claude", "worktrees", "probe")
        for path in (os.path.join(cls.worktree, "src"), os.path.join(cls.root, "app"),
                     os.path.join(cls.root, ".claude", "worktrees", "other")):
            os.makedirs(path)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def refused(self, text, cwd=None, additional=None):
        return bool(worktrees.refusal(text, cwd or self.worktree, [self.base] if additional is None else additional))

    def test_a_cd_that_would_stay_in_the_checkout(self):
        for text in ("cd '%s' && pwd", "cd '%s/app'", "ls; cd '%s'", "pushd '%s'", "cd '%s/.claude/worktrees/other'",
                     "cd src; cd '%s'"):
            with self.subTest(text=text):
                self.assertTrue(self.refused(text % self.root))
        self.assertTrue(self.refused("cd ../../.."))

    def test_calls_that_leave_the_session_where_it_may_work(self):
        for text in ("cd src && ls", "cd '%s/src'" % self.worktree, "cd /tmp", "pwd", "git -C '%s' status" % self.root,
                     "(cd '%s' && ls)" % self.root, "cd '%s' && ls && cd '%s'" % (self.root, self.worktree),
                     "echo 'cd %s'" % self.root, "x=$(cd '%s' && pwd)" % self.root, "cd '%s" % self.root,
                     "python3 - <<'EOF'\ncd %s\nEOF" % self.root):
            with self.subTest(text=text):
                self.assertFalse(self.refused(text))

    def test_uncertain_targets_are_left_alone(self):
        for text in ("cd $REPO", "cd -", "cd", "cd '%s' | cat" % self.root, "cd '%s' &" % self.root, "popd",
                     "if true; then cd '%s'; fi" % self.root):
            with self.subTest(text=text):
                self.assertFalse(self.refused(text))

    def test_without_an_additional_directory_claude_code_undoes_the_cd(self):
        self.assertFalse(self.refused("cd '%s'" % self.root, additional=[]))
        self.assertFalse(self.refused("cd '%s'" % self.root, additional=["/somewhere/else"]))

    def test_sessions_outside_a_worktree(self):
        self.assertFalse(self.refused("cd '%s'" % self.root, cwd=os.path.join(self.root, "app")))
        self.assertFalse(self.refused("cd '%s'" % self.root, cwd=os.path.join(self.root, ".claude", "worktrees")))

    def test_recovery_names_the_worktree(self):
        error = ("This session is isolated in the worktree /r/.claude/worktrees/x, but this command's working directory "
                 "resolved to the shared checkout (/r). Refusing to run it there")
        self.assertIn('"/r/.claude/worktrees/x"', worktrees.recovery(error))
        for other in (None, "", "Exit code 1\nls: no such file"):
            self.assertIsNone(worktrees.recovery(other))


if __name__ == "__main__":
    unittest.main()
