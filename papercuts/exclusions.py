"""Commands listed in sandbox.excludedCommands that stay in the sandbox because of how the call is written.

Claude Code takes a Bash call out of the sandbox only when an entry covers every command in it, and keeps it inside for
several other shapes. The command then fails with an error that never mentions the sandbox: Docker "not running", a TLS
error, a password prompt, a 404. Nothing tells Claude why, so it diagnoses the wrong thing.

Every rule below was measured, not read from a description: see measure/exclusions.py and measure/results/. A shape
that was not measured is taken as leaving the sandbox, so the hook stays silent about it.
"""
import os
import re

from papercuts import shell

# Assignments in front of a command that do not keep it in the sandbox. Any other name does.
HARMLESS_VARIABLES = set("""
ANTHROPIC_API_KEY BLOCKSIZE BLOCK_SIZE CGO_ENABLED CHARSET CI CLICOLOR CLICOLOR_FORCE COLORTERM FORCE_COLOR GCC_COLORS
GIT_TERMINAL_PROMPT GO111MODULE GOARCH GOEXPERIMENT GOOS GREP_COLOR GREP_COLORS LANG LANGUAGE LC_TIME LS_COLORS NODE_ENV
NO_COLOR PYTEST_DISABLE_PLUGIN_AUTOLOAD PYTHONDONTWRITEBYTECODE PYTHONUNBUFFERED RUST_BACKTRACE RUST_LOG TERM TIME_STYLE TZ
""".split())
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)\+?=(.*)", re.S)
PLAIN_VALUE = re.compile(r"[\w./:@%+,=-]*")

# Programs that run the rest of their arguments. Claude Code looks through the first group and not through the second.
TRANSPARENT = {"env": ("-u", "-C", "-S"), "nohup": (), "time": (), "timeout": ("-s", "-k"), "nice": ("-n",), "stdbuf": ()}
OPAQUE = {"command": (), "exec": ("-a",), "eval": (), "builtin": (), "noglob": (),
          "nocorrect": (), "sudo": ("-u", "-g", "-p", "-C", "-D", "-h", "-r", "-t"), "doas": ("-u", "-C"),
          "xargs": ("-I", "-n", "-P", "-L", "-s", "-d", "-a", "-E"), "setsid": (), "ionice": ("-c", "-n", "-p"),
          "caffeinate": ("-t", "-w"), "unshare": ()}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
GIT_STAYS = {"-C": True, "-c": True, "--git-dir": True, "--work-tree": True, "--exec-path": False, "--config-env": True}
DIRECTORY = {"cd", "pushd", "popd"}
BRACES = re.compile(r"\{[^{}\s]*(?:,|\.\.)[^{}\s]*\}")
TMPDIR = re.compile(r"\$(?:TMPDIR\b|\{TMPDIR\b)")

# reason -> (what the call does, what to do instead)
REASONS = {
    "directory": ("changes directory with `{detail}`", "run `cd` in a call of its own first (it carries over), then the command"),
    "git": ("puts `{detail}` before the git subcommand", "run git from that folder instead (a `cd` in an earlier call carries over)"),
    "other": ("also runs `{detail}`, which is not excluded", "run the excluded command in a call of its own and use its output in the next call"),
    "redirect": ("redirects with `{detail}`", "drop the redirection (`2>&1` is fine) and write the file in another call"),
    "substitution": ("contains `$(…)`, a backquote or `<(…)`, which counts even inside quotes", "write the value out literally"),
    "group": ("runs it in a subshell, a group, a loop or a condition", "run it at the top level, one call per command"),
    "variable": ("sets `{detail}` in front of it", "use a command-line option instead of the variable"),
    "wrapper": ("runs it through `{detail}`", "start the call with the command itself"),
    "path": ("writes the program as `{detail}`", "write the program the way the excludedCommands entry does"),
    "quoting": ("quotes part of the command name, `{detail}`", "write the command name without quotes"),
    "braces": ("has the brace expansion `{detail}`", "write the words out"),
    "equals": ("has the unquoted word `{detail}`", "quote that word"),
    "ansi": ("uses `$'…'`", "use plain quotes"),
}


def compile_entry(entry):
    """An excludedCommands entry has the syntax of a Bash(...) permission rule."""
    entry = " ".join(entry.split())
    if entry.endswith(":*"):
        entry = entry[:-2] + " *"
    tail = ""
    if entry.endswith(" *"):
        entry, tail = entry[:-2], "(?: .*)?"
    return re.compile(".*".join(re.escape(part) for part in entry.split("*")) + tail, re.S)


class Finding:
    """names: the excluded commands in the call. reasons: [(key, detail)], why the call stays in the sandbox."""

    def __init__(self):
        self.names, self.reasons = [], []

    def add(self, key, detail=""):
        if key not in [known for known, _ in self.reasons]:
            self.reasons.append((key, detail))


class Analysis:
    def __init__(self, text, entries):
        self.entries = [compile_entry(entry) for entry in entries]
        self.finding = Finding()
        self.line = shell.parse(text)
        for command in self.line.commands:
            self.command(command)
        if self.line.control or any(command.depth for command in self.line.commands):
            self.finding.add("group")

    def matches(self, words):
        joined = " ".join(words)
        return bool(joined) and any(entry.fullmatch(joined) for entry in self.entries)

    def command(self, command):
        found, words = self.finding, list(command.words)
        for operator, target in command.redirects:
            if not (operator in (">&", "<&") and target.raw.isdigit()):
                found.add("redirect", operator + (" " + target.raw if len(target.raw) < 40 else ""))
        for word in words + [target for _, target in command.redirects]:
            if any(mark in word.raw for mark in shell.SUBSTITUTIONS + ("`",)):
                found.add("substitution")
            if BRACES.search(word.bare):
                found.add("braces", BRACES.search(word.bare).group(0))
            if word.bare.startswith("="):
                found.add("equals", word.raw)
            if word.ansi:
                found.add("ansi")
        if command.nested:
            found.add("substitution")
        words = self.unwrap(words)
        if not words:
            if command.words:
                found.add("other", command.words[0].raw)   # only assignments
            return
        if words[0].text in DIRECTORY:
            found.add("directory", words[0].text)
            return
        name = self.excluded_name(words)
        if name:
            found.names.append(name)
        else:
            found.add("other", words[0].text)

    def unwrap(self, words):
        """The command without its assignments and wrappers, noting the ones that keep it in the sandbox."""
        found = self.finding
        while words:
            assignment = ASSIGNMENT.fullmatch(words[0].raw)
            name = os.path.basename(words[0].text)
            if assignment:
                if assignment.group(1) not in HARMLESS_VARIABLES or not PLAIN_VALUE.fullmatch(assignment.group(2)):
                    found.add("variable", assignment.group(1) + "=")
                words = words[1:]
            elif name in SHELLS:
                script = next((i for i, word in enumerate(words) if i and re.fullmatch(r"-[a-z]*c", word.text)), 0)
                if not script or script + 1 >= len(words):
                    return words
                found.add("wrapper", name + " -c")
                commands = shell.nested_commands(words[script + 1].text)
                for command in commands[1:]:
                    self.command(command)
                return self.unwrap(commands[0].words) if commands else []
            elif name in TRANSPARENT or name in OPAQUE:
                if name in OPAQUE:
                    found.add("wrapper", name)
                options = TRANSPARENT.get(name) or OPAQUE.get(name) or ()
                words = words[1:]
                while words and words[0].text.startswith("-"):
                    words = words[2 if words[0].text in options else 1:]
                if name == "timeout":
                    words = words[1:]   # the duration
            else:
                break
        return words

    def excluded_name(self, words):
        """The command as it is known to the exclusion list, or None when no entry is about it."""
        found, raw, text = self.finding, [word.raw for word in words], [word.text for word in words]
        name = text[0]
        if text[0] == "git":
            index = 1
            while index < len(text) and text[index].startswith("-"):
                option, joined, _ = text[index].partition("=")
                size = 2 if GIT_STAYS.get(option) and not joined else 1
                if option in GIT_STAYS:
                    rest = text[:1] + text[index + size:]
                    if self.matches(raw) or self.matches(rest):
                        found.add("git", option)
                        return "git"
                index += size
        if self.matches(raw):
            return name
        if self.matches(text):
            found.add("quoting", next(word.raw for word in words if word.raw != word.text))
            return name
        if "/" in name and self.matches([os.path.basename(name)] + text[1:]):
            found.add("path", name)
            return os.path.basename(name)
        return None

    def reads_tmpdir(self):
        words = [word for command in self.line.commands
                 for word in command.words + [target for _, target in command.redirects]]
        return any(TMPDIR.search(word.live) for word in words)


def analyse(text, entries):
    """(Finding or None, True when an excluded call that leaves the sandbox expands $TMPDIR)."""
    if not entries:
        return None, False
    try:
        analysis = Analysis(text, entries)
    except ValueError:
        return None, False
    if not analysis.finding.names:
        return None, False
    if analysis.finding.reasons:
        return analysis.finding, False
    return None, analysis.reads_tmpdir()


# What a command says when the sandbox stopped it. Only used to decide whether a call that ended with status 0 (a
# failure hidden by a pipe or by `;`) deserves the note.
SYMPTOMS = re.compile(
    r"operation not permitted|permission denied|read-only file system|could not resolve host|temporary failure in name"
    r"|name or service not known|network is unreachable|connection refused|x509|OSStatus|certificate"
    r"|docker daemon|could not read (?:username|password)|host key verification failed|authentication failed"
    r"|not logged in|unauthorized|\b40[134]\b", re.I)


def describe(finding, happened):
    names = ", ".join("`%s`" % name for name in dict.fromkeys(finding.names))
    causes = [REASONS[key][0].format(detail=detail) for key, detail in finding.reasons[:3]]
    fixes = [REASONS[key][1] for key, _ in finding.reasons[:3]]
    return "%s is in sandbox.excludedCommands, but this call %s the sandbox because it %s. To run it outside: %s." % (
        names, happened, "; and ".join(causes), "; ".join(fixes))


def explain(finding):
    return describe(finding, "ran inside") + (
        " If the error is about the network, credentials, a socket or permissions, the sandbox is the likely cause, not "
        "the command.")


def refuse(finding):
    return describe(finding, "would run inside")


def tmpdir_note(inside):
    return ("This call runs outside the sandbox, where $TMPDIR is not the folder sandboxed commands get (%s). A file "
            "that a sandboxed command wrote to $TMPDIR is not the one this call sees. Write the path literally." % inside)
