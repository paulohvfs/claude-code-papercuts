import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from papercuts import leftovers

LINUX = sys.platform.startswith("linux")


class LeftoversTest(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="papercuts-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        if not LINUX:   # the rules are the same everywhere; only the mount table is Linux's
            for patch in (mock.patch.object(leftovers.sys, "platform", "linux"),
                          mock.patch.object(leftovers, "mounted", lambda paths: set()),
                          mock.patch.object(leftovers, "other_sessions", set)):
                patch.start()
                self.addCleanup(patch.stop)

    def put(self, name, text="", mode=0o444, age=60):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, mode)
        os.utime(path, (time.time() - age,) * 2)
        return path

    def removed(self):
        return leftovers.clean(self.root)[0]

    def test_removes_what_a_killed_session_leaves(self):
        paths = [self.put(name) for name in leftovers.IN_FOLDER + (".git/config.lock",)]
        paths += [self.put(".claude/" + name) for name in leftovers.IN_CLAUDE]
        self.assertEqual(sorted(self.removed()), sorted(paths))
        self.assertFalse(any(os.path.exists(path) for path in paths))
        self.assertTrue(os.path.exists(os.path.join(self.root, ".git", "config")))

    def test_keeps_everything_else(self):
        tracked = self.put(".gitmodules")
        subprocess.run(["git", "-C", self.root, "add", "-f", ".gitmodules"], check=True)
        kept = [self.put(".bashrc", "export X=1\n"), self.put(".mcp.json", mode=0o644), self.put(".zshrc", age=1),
                self.put("empty.txt"), self.put(".git/index.lock"), self.put("sub/.bashrc")]
        os.makedirs(os.path.join(self.root, ".claude", "agents"))
        os.symlink("/dev/null", os.path.join(self.root, ".profile"))
        self.assertEqual(self.removed(), [])
        for path in kept + [tracked, os.path.join(self.root, ".profile"), os.path.join(self.root, ".claude", "agents")]:
            self.assertTrue(os.path.lexists(path), path)

    def test_a_fresh_or_writable_config_lock_belongs_to_a_running_git(self):
        self.put(".git/config.lock", mode=0o644)
        self.assertEqual(self.removed(), [])
        self.put(".git/config.lock", age=2)
        self.assertEqual(self.removed(), [])

    def test_never_the_home_folder(self):
        path = self.put(".bashrc")
        with mock.patch.dict(os.environ, HOME=self.root):
            self.assertEqual(self.removed(), [])
        self.assertTrue(os.path.exists(path))

    def test_keeps_what_a_sandbox_has_mounted(self):
        path, other = self.put(".bashrc"), self.put(".zshrc")
        with mock.patch.object(leftovers, "mounted", lambda paths: {path}):
            self.assertEqual(leftovers.clean(self.root), ([other], []))

    def test_keeps_and_reports_what_another_session_may_mount_next(self):
        path, elsewhere = self.put(".bashrc"), os.path.join(self.root, "sub")
        os.makedirs(elsewhere)
        lock = self.put(".git/config.lock")
        with mock.patch.object(leftovers, "other_sessions", lambda: {self.root}):
            self.assertEqual(leftovers.clean(self.root), ([], [path, lock]))
        with mock.patch.object(leftovers, "other_sessions", lambda: {elsewhere}):   # it shares the git folder only
            self.assertEqual(leftovers.clean(self.root), ([path], [lock]))

    def test_keeps_a_tracked_file_whatever_git_is_told(self):
        path = self.put(".gitmodules")
        subprocess.run(["git", "-C", self.root, "add", "-f", ".gitmodules"], check=True)
        other = os.path.join(self.root, "other")
        subprocess.run(["git", "init", "-q", other], check=True)
        with mock.patch.dict(os.environ, GIT_DIR=os.path.join(other, ".git")):   # as inside a git hook
            self.assertEqual(self.removed(), [])
        with open(os.path.join(self.root, ".git", "config"), "w") as handle:
            handle.write("not a config")
        self.assertEqual(self.removed(), [])
        self.assertTrue(os.path.exists(path))

    def test_a_symlinked_claude_folder(self):
        shared = os.path.join(self.root, "shared")
        os.makedirs(shared)
        os.symlink("shared", os.path.join(self.root, ".claude"))
        tracked, path = self.put("shared/settings.json"), self.put("shared/hooks")
        subprocess.run(["git", "-C", self.root, "add", "-f", tracked], check=True)
        self.assertEqual(self.removed(), [path])

    def test_folder_outside_git(self):
        shutil.rmtree(os.path.join(self.root, ".git"))
        path = self.put(".mcp.json")
        self.assertEqual(self.removed(), [path])

    def sandbox(self, *arguments):
        """A bubblewrap sandbox with these mounts, running until the test ends."""
        ready = os.path.join(self.root, "ready")
        process = subprocess.Popen(["bwrap", "--die-with-parent", "--dev-bind", "/", "/"] + list(arguments)
                                   + ["sh", "-c", "touch '%s'; exec sleep 30" % ready])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(100):
            if os.path.exists(ready):
                return process
            time.sleep(0.05)
        self.fail("bubblewrap did not start")

    @unittest.skipUnless(LINUX and shutil.which("bwrap"), "needs Linux and bubblewrap")
    def test_a_file_mounted_in_a_running_sandbox_is_kept(self):
        path = self.put(".profile")
        process = self.sandbox("--ro-bind", "/dev/null", path)
        self.assertEqual(self.removed(), [])
        process.kill()
        process.wait()
        time.sleep(0.3)
        self.assertEqual(self.removed(), [path])

    @unittest.skipUnless(LINUX and shutil.which("bwrap"), "needs Linux and bubblewrap")
    def test_a_sandbox_that_knows_the_file_by_another_path(self):
        self.put(".profile")
        os.makedirs(os.path.join(self.root, "shared"))
        os.symlink("shared", os.path.join(self.root, ".claude"))
        self.put("shared/settings.json")
        elsewhere = tempfile.mkdtemp(prefix="papercuts-")
        self.addCleanup(shutil.rmtree, elsewhere, True)
        self.sandbox("--ro-bind", "/dev/null", os.path.join(self.root, "shared", "settings.json"), "--bind", self.root,
                     elsewhere, "--ro-bind", "/dev/null", os.path.join(elsewhere, ".profile"))
        self.assertEqual(self.removed(), [])

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_other_sessions(self):
        fake = os.path.join(self.root, "claude")
        shutil.copy(shutil.which("sleep"), fake)
        process = subprocess.Popen([fake, "30"], cwd=self.root)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        time.sleep(0.3)
        self.assertIn(self.root, leftovers.other_sessions())

    def test_mountinfo_escapes(self):
        self.assertEqual(leftovers.unescape("/a\\040b\\134c"), "/a b\\c")


if __name__ == "__main__":
    unittest.main()
