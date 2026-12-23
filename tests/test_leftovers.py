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
                          mock.patch.object(leftovers, "mount_points", lambda: set())):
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

    def test_removes_what_a_killed_session_leaves(self):
        paths = [self.put(name) for name in leftovers.NAMES + (".git/config.lock",)]
        self.assertEqual(sorted(leftovers.clean([self.root, self.root])), sorted(paths))
        self.assertFalse(any(os.path.exists(path) for path in paths))
        self.assertTrue(os.path.exists(os.path.join(self.root, ".git", "config")))

    def test_keeps_everything_else(self):
        tracked = self.put(".gitmodules")
        subprocess.run(["git", "-C", self.root, "add", "-f", ".gitmodules"], check=True)
        kept = [self.put(".bashrc", "export X=1\n"), self.put(".mcp.json", mode=0o644), self.put(".zshrc", age=1),
                self.put("empty.txt"), self.put(".git/index.lock"), self.put("sub/.bashrc")]
        os.makedirs(os.path.join(self.root, ".claude", "agents"))
        os.symlink("/dev/null", os.path.join(self.root, ".profile"))
        self.assertEqual(leftovers.clean([self.root]), [])
        for path in kept + [tracked, os.path.join(self.root, ".profile"), os.path.join(self.root, ".claude", "agents")]:
            self.assertTrue(os.path.lexists(path), path)

    def test_a_fresh_or_writable_config_lock_belongs_to_a_running_git(self):
        self.put(".git/config.lock", mode=0o644)
        self.assertEqual(leftovers.clean([self.root]), [])
        self.put(".git/config.lock", age=2)
        self.assertEqual(leftovers.clean([self.root]), [])

    def test_never_the_home_folder(self):
        path = self.put(".bashrc")
        with mock.patch.dict(os.environ, HOME=self.root):
            self.assertEqual(leftovers.clean([self.root, "/"]), [])
        self.assertTrue(os.path.exists(path))

    def test_keeps_everything_when_a_sandbox_cannot_be_looked_into(self):
        path = self.put(".bashrc")
        with mock.patch.object(leftovers, "mount_points", lambda: None):
            self.assertEqual(leftovers.clean([self.root]), [])
        self.assertTrue(os.path.exists(path))

    def test_folder_outside_git(self):
        shutil.rmtree(os.path.join(self.root, ".git"))
        path = self.put(".mcp.json")
        self.assertEqual(leftovers.clean([self.root]), [path])

    @unittest.skipUnless(LINUX and shutil.which("bwrap"), "needs Linux and bubblewrap")
    def test_a_file_mounted_in_a_running_sandbox_is_kept(self):
        path = self.put(".profile")
        ready = os.path.join(self.root, "ready")
        sandbox = subprocess.Popen(["bwrap", "--die-with-parent", "--dev-bind", "/", "/", "--ro-bind", "/dev/null", path,
                                    "sh", "-c", "touch '%s'; exec sleep 30" % ready])
        try:
            for _ in range(100):
                if os.path.exists(ready):
                    break
                time.sleep(0.05)
            self.assertTrue(os.path.exists(ready), "bubblewrap did not start")
            self.assertEqual(leftovers.clean([self.root]), [])
        finally:
            sandbox.kill()
            sandbox.wait()
        time.sleep(0.3)
        self.assertEqual(leftovers.clean([self.root]), [path])

    def test_mountinfo_escapes(self):
        self.assertEqual(leftovers.unescape("/a\\040b\\134c"), "/a b\\c")


if __name__ == "__main__":
    unittest.main()
