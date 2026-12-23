"""The Claude Code settings a hook needs and is not given: which files apply, and what they add up to.

Hooks do not receive the effective sandbox configuration (anthropics/claude-code#113778), so the files are read here.
What does not come from a file is missed: `claude --settings`, a macOS configuration profile, and the settings an
organization sets in its admin console.
"""
import glob
import json
import os
import shutil
import sys

from papercuts import repository

MANAGED = {"darwin": "/Library/Application Support/ClaudeCode"}.get(sys.platform, "/etc/claude-code")


def read(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:   # Claude Code accepts a BOM
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def section(data, *names):
    for name in names:
        data = data.get(name)
        if not isinstance(data, dict):
            return {}
    return data


def strings(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


class Settings:
    def __init__(self, project):
        user = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        self.managed = [read(os.path.join(MANAGED, "managed-settings.json"))]
        self.managed += [read(path) for path in sorted(glob.glob(os.path.join(MANAGED, "managed-settings.d", "*.json")))]
        self.user = read(os.path.join(user, "settings.json"))
        # settings.json is the one of the worktree or subfolder the session is in, settings.local.json never is
        self.repository = [read(os.path.join(project, ".claude", "settings.json")),
                           read(os.path.join(repository.main_checkout(project), ".claude", "settings.local.json"))]

    def excluded_commands(self):
        """The excludedCommands entries in effect, or [] when no command of this session leaves the sandbox by them."""
        if not self.sandboxed():
            return []
        managed = [section(data, "sandbox") for data in self.managed]
        layers = managed[:]
        if not any(data.get("allowManagedExcludedCommandsOnly") for data in managed):
            layers.append(section(self.user, "sandbox"))
            locked = any(data.get("allowUnsandboxedCommands") is False
                         or section(data, "network").get("allowManagedDomainsOnly") for data in managed)
            if not locked:   # an admin lock makes Claude Code ignore the entries a repository brings
                layers += [section(data, "sandbox") for data in self.repository]
        return [entry for layer in layers for entry in strings(layer.get("excludedCommands")) if entry.strip()]

    def sandboxed(self):
        enabled = None
        for data in [self.user] + self.repository + self.managed:   # the last one that says so wins
            value = section(data, "sandbox").get("enabled")
            enabled = value if isinstance(value, bool) else enabled
        if not enabled or os.environ.get("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB") == "1":
            return False
        # without these Claude Code runs the commands with no sandbox
        return not sys.platform.startswith("linux") or all(map(shutil.which, ("bwrap", "socat")))
