"""Commands listed in sandbox.excludedCommands that stay in the sandbox because of how the call is written.

Claude Code takes a Bash call out of the sandbox only when an entry covers every command in it, and keeps it inside for
several other shapes. The command then fails with its own error: Docker "not running", a TLS error, a password prompt, a
404. Nothing says that the exclusion did not apply, or why, so Claude diagnoses the wrong thing.

Every rule below was measured, not read from a description: see measure/exclusions.py and measure/results/. A shape
that was not measured is taken as leaving the sandbox, so the hook stays silent about it.
"""
import os
import re

from papercuts import shell

# Assignments in front of a command that do not keep it in the sandbox, with the values that go through. Any other does.
PLAIN, NUMBER, LOCALE = r"[\w./:@%+,=-]*", r"\d+", r"(?i:C|POSIX|(?:[\w-]+\.)?utf-?8(?:@\w+)?)"
HARMLESS_VARIABLES = dict.fromkeys("""
ANTHROPIC_API_KEY BLOCKSIZE BLOCK_SIZE CGO_ENABLED CHARSET CI CLICOLOR CLICOLOR_FORCE COLORTERM DEBIAN_FRONTEND FORCE_COLOR
GCC_COLORS GIT_TERMINAL_PROMPT GO111MODULE GOARCH GOEXPERIMENT GOOS GREP_COLOR GREP_COLORS LANG LANGUAGE LC_TIME LSCOLORS
LS_COLORS NODE_ENV NO_COLOR PYTEST_DISABLE_PLUGIN_AUTOLOAD PYTHONDONTWRITEBYTECODE PYTHONUNBUFFERED RUST_BACKTRACE RUST_LOG
TERM TIME_STYLE TZ
""".split(), PLAIN)
HARMLESS_VARIABLES.update(COLUMNS=NUMBER, LINES=NUMBER, LC_ALL=LOCALE, LC_CTYPE=LOCALE)
VARIABLE = re.compile(r"(\"?)\$(?:(\w+)|\{(\w+)\})\1")   # a word that is one variable
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)\+?=(.*)", re.S)

# Programs that run the rest of their arguments. Claude Code looks through the first group and not through the second.
TRANSPARENT = {"env": ("-u", "-C", "-S"), "nohup": (), "time": (), "timeout": ("-s", "-k"), "nice": ("-n",), "stdbuf": ()}
OPAQUE = {"command": (), "exec": ("-a",), "eval": (), "builtin": (), "noglob": (),
          "nocorrect": (), "sudo": ("-u", "-g", "-p", "-C", "-D", "-h", "-r", "-t"), "doas": ("-u", "-C"),
          "xargs": ("-I", "-n", "-P", "-L", "-s", "-d", "-a", "-E"), "setsid": (), "ionice": ("-c", "-n", "-p"),
          "caffeinate": ("-t", "-w"), "unshare": ()}
LOOKUP = re.compile(r"-p?[vV]")   # `command -v X` only says where X is
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# Options before the git subcommand that keep it in the sandbox -> (takes a value, the reason to give)
GIT_STAYS = {"-C": (True, "git-folder"), "--git-dir": (True, "git-folder"), "--work-tree": (True, "git-folder"),
             "-c": (True, "git-option"), "--config-env": (True, "git-option"), "--exec-path": (False, "git-option")}
DIRECTORY = {"cd", "pushd", "popd"}
PIPES, INPUT = ("|", "|&"), ("<", "<<", "<<-", "<<<", "<>")
BRACES = re.compile(r"\{[^{}\s]*\}")   # an expansion when there is a comma or `..` in it
EQUALS = re.compile(r"=(?:$|(?:''|\"\")*(?:['\"]?[A-Za-z_]|\"?\$))")   # zsh reads =name as the path of that command
TMPDIR = re.compile(r"\$(?:TMPDIR\b|\{TMPDIR\b)")

# reason -> (what the call does, what to do instead)
REASONS = {
    "directory": ("changes directory with `{detail}`",
                  "run `cd` in a call of its own first, then the command. The `cd` carries over only if the folder is inside the "
                  "project or an additional directory; for any other, name the folder with an option of the command, such as "
                  "`make -C DIR`"),
    "git-folder": ("puts `{detail}` before the git subcommand",
                   "run `cd` to that folder in a call of its own first, then git without the option. The `cd` carries over "
                   "only if the folder is inside the project or an additional directory; for any other, the exclusion covers "
                   "no form of it"),
    "git-option": ("puts `{detail}` before the git subcommand",
                   "leave the option out. If git needs it, the user can set it in the git configuration"),
    "other": ("also runs `{detail}`, which is not excluded",
              "run the excluded command in a call of its own and use its output in the next call"),
    "input": ("gives the command input with `{detail}`",
              "pass the input as an argument or an option (`-c '...'`, `-f FILE`). Do not just drop it: the command would read "
              "nothing and could still succeed. If it only reads stdin, the exclusion covers no form of it"),
    "redirect": ("redirects with `{detail}`", "drop the redirection (`2>&1` is fine) and write the file in another call"),
    "substitution": ("contains `$(…)`, a backquote or `<(…)`, which counts even inside quotes",
                     "write the value out literally"),
    "group": ("runs it in a subshell, a group, a loop, a condition or a function", "run it at the top level, one call per command"),
    "variable": ("sets `{detail}` in front of it", "use a command-line option instead of the variable"),
    "wrapper": ("runs it through `{detail}`", "start the call with the command itself"),
    "path": ("writes the program as `{detail}`",
             "write the program the way the excludedCommands entry does, if that starts the same program"),
    "expansion": ("takes the command name from `{detail}`", "write the command name itself"),
    "quoting": ("quotes part of the command name, `{detail}`", "write the command name without quotes"),
    "braces": ("has the brace expansion `{detail}`", "write the words out"),
    "equals": ("has the unquoted word `{detail}`", "put that whole word in quotes, the `=` too"),
    "ansi": ("uses `$'…'`", "use plain quotes"),
}
# In a subagent every call starts in the same folder, whatever an earlier `cd` did.
SUBAGENT = {
    "directory": "name the folder with an option of the command, such as `make -C DIR`, or leave the `cd` out if that is "
                 "where the subagent starts. A `cd` in an earlier call does not carry over in a subagent",
    "git-folder": "leave this command to the main conversation. In a subagent a `cd` in an earlier call does not carry over, so "
                  "the exclusion covers no form of git in another folder",
}


def covers(entry, text):
    """Whether an excludedCommands entry, which has the syntax of a Bash(...) permission rule, is about this command."""
    entry = re.sub(r"\s+", " ", entry)
    if entry.endswith(":*"):   # a literal prefix: another `*` before it is not a wildcard
        return text == entry[:-2] or text.startswith(entry[:-2] + " ")
    first, *middle = entry.split("*")
    if not middle:
        return text == entry
    if middle == [""] and first.endswith(" ") and text == first[:-1]:   # `docker *` is about `docker` too
        return True
    last = middle.pop()
    position, end = len(first), len(text) - len(last)
    if position > end or not text.startswith(first) or not text.endswith(last):
        return False
    for part in middle:
        position = text.find(part, position, end)
        if position < 0:
            return False
        position += len(part)
    return True


class Finding:
    """names: the excluded commands in the call. reasons: (key, detail) pairs, why the call stays in the sandbox.
    certain: one of them is the command of an entry, and not there on purpose: `command X` is a way to ask for the sandbox,
    and `/path/X` may be another program than X."""

    def __init__(self):
        self.names, self.reasons, self.certain = [], {}, False   # reasons: a dict only to keep each pair once, in order

    def add(self, key, detail=""):
        self.reasons[key, detail] = True


class Analysis:
    def __init__(self, text, entries):
        self.entries, self.line = entries, shell.parse(text)
        self.values = {}   # what the assignments in the call give to each variable
        for command in self.line.commands:
            found = [ASSIGNMENT.fullmatch(word.raw) for word in command.words]
            if all(found):
                for name, value in (each.groups() for each in found):
                    self.values.setdefault(name, set()).add(value)
        findings, feeds = [], False
        for command in reversed(self.line.commands):   # from the end, to know what each command pipes into
            self.finding = Finding()
            feeds = feeds and command.after in PIPES
            self.command(command, feeds)
            feeds = feeds or bool(self.finding.names)
            findings.append(self.finding)
        self.finding = Finding()
        for finding in reversed(findings):
            self.finding.names += finding.names
            self.finding.reasons.update(finding.reasons)
            self.finding.certain |= finding.certain
        if self.line.control or any(command.depth for command in self.line.commands):
            self.finding.add("group")

    def matches(self, words):
        joined = " ".join(words)
        return bool(joined) and any(covers(entry, joined) for entry in self.entries)

    def command(self, command, feeds=False):
        """feeds: an excluded command reads the output of this one."""
        found, words = self.finding, list(command.words)
        for operator, target in command.redirects:
            if not (operator in (">&", "<&") and target.raw.isdigit()):
                key = "input" if operator in INPUT and target.text != "/dev/null" else "redirect"
                found.add(key, operator + (" " + target.raw if len(target.raw) < 40 else ""))
        for word in words + [target for _, target in command.redirects]:
            if any(mark in word.raw for mark in shell.SUBSTITUTIONS + ("`",)):
                found.add("substitution")
            braces = next((part for part in BRACES.findall(word.bare) if "," in part or ".." in part), None)
            if braces:
                found.add("braces", braces.replace("\0", "…"))
            if EQUALS.match(word.raw):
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
        if words[0].text in self.line.functions:
            return
        if words[0].text in DIRECTORY:
            found.add("directory", words[0].text)
            return
        name = self.excluded_name(words)
        if name:
            found.names.append(name)
            found.certain |= ("wrapper", "command") not in found.reasons and not any(key == "path" for key, _ in found.reasons)
        elif feeds:
            found.add("input", words[0].text + " |")
        else:
            found.add("other", words[0].text)

    def unwrap(self, words):
        """The command without its assignments and wrappers, noting the ones that keep it in the sandbox."""
        found = self.finding
        while words:
            assignment = ASSIGNMENT.fullmatch(words[0].raw)
            name = os.path.basename(words[0].text)
            if assignment:
                harmless = HARMLESS_VARIABLES.get(assignment.group(1))
                if not harmless or not re.fullmatch(harmless, assignment.group(2)):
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
            elif name == "caffeinate" and self.matches([word.raw for word in words]):
                break   # Claude Code knows nothing special about it, so an entry can be about it as about any command
            elif name == "command" and len(words) > 1 and LOOKUP.fullmatch(words[1].text):
                break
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
        variable = VARIABLE.fullmatch(raw[0])
        values = self.values.get(variable.group(2) or variable.group(3), ()) if variable else ()
        value = next(iter(values)) if len(values) == 1 else "$"
        if re.fullmatch(PLAIN, value):
            known = shell.Word()
            known.add(value)
            name = self.excluded_name([known] + words[1:])
            if name:
                found.add("expansion", raw[0])
            return name
        name = text[0]
        if name == "git":
            index, rest, stays = 1, ["git"], []
            while index < len(text) and text[index].startswith("-"):
                option, joined, _ = text[index].partition("=")
                takes_value, reason = GIT_STAYS.get(option, (False, None))
                if reason:
                    stays.append((reason, option))
                else:
                    rest.append(text[index])
                index += 2 if takes_value and not joined else 1
            if stays and (self.matches(raw) or self.matches(rest + text[index:])):
                for reason, option in stays:
                    found.add(reason, option)
                return name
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


def describe(finding, happened, subagent):
    names = ", ".join("`%s`" % name for name in dict.fromkeys(finding.names))
    details = {}
    for key, detail in finding.reasons:
        details.setdefault(key, []).append(detail)
    causes = [REASONS[key][0].format(detail="`, `".join(found[:3] + ["…"] * (len(found) > 3)))
              for key, found in details.items()]
    fixes = [(subagent and SUBAGENT.get(key)) or REASONS[key][1] for key in details]
    text = "%s is in sandbox.excludedCommands, but this call %s the sandbox because it %s. " % (
        names, happened, "; and ".join(causes))
    if len(fixes) == 1:
        return text + "To run it outside, %s." % fixes[0]
    return text + "To run it outside, change all of these: " + " ".join("(%d) %s." % each for each in enumerate(fixes, 1))


def explain(finding, subagent=False):
    return describe(finding, "ran inside", subagent) + (
        " If the error is about the network, credentials, a socket or permissions, the sandbox is the likely cause, not "
        "the command.")


def refuse(finding, subagent=False):
    return describe(finding, "would run inside", subagent) + (
        " If it is meant to run inside, put `command` in front of `%s`." % finding.names[0])


def tmpdir_note(inside):
    return ("This call runs outside the sandbox, where $TMPDIR is not the folder sandboxed commands get (%s). A file "
            "that a sandboxed command wrote to $TMPDIR is not the one this call sees. Write the path literally." % inside)
