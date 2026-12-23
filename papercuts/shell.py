"""Just enough of a shell reader to say which commands a Bash tool call runs, and in what shape.

parse() raises ValueError on anything it is not sure about, and every caller then stays silent.
"""
import re

SEPARATORS = ("&&", "||", ";;", ";&", "|&", ";", "|", "&", "\n")
REDIRECTS = ("&>>", "&>", "<<<", "<<-", "<<", "<>", "<&", ">>", ">&", ">|", "<", ">")
OPENERS = {"{", "if", "then", "elif", "else", "while", "until", "do"}   # a command follows on the same line
CLOSERS = {"}", "fi", "done"}
LOOPS = {"for", "select"}   # the words up to `do` are a list, not a command
UNSUPPORTED = {"case", "function", "coproc"}
SUBSTITUTIONS = ("$(", "<(", ">(")
ORDINARY = re.compile(r"[^\s\\'\"`$;&|<>()#]+")   # a run of characters that mean nothing to the shell on their own


class Word:
    """raw: as written. text: without its quotes. bare: raw with every quoted part, ${...} and $(...) blanked out.
    live: raw with only the parts the shell never expands blanked out (single quotes, backslash escapes)."""

    def __init__(self):
        self.raw = self.text = self.bare = self.live = ""
        self.ansi = False   # has a $'...' part

    def add(self, raw, text=None, quoted=False, live=True):
        self.raw += raw
        self.text += raw if text is None else text
        self.bare += "\0" if quoted else raw
        self.live += raw if live else "\0"


class Command:
    def __init__(self, depth):
        self.words, self.redirects = [], []   # redirects: [(operator, target Word)]
        self.depth, self.after = depth, ""   # after: the separator that follows it
        self.nested = False   # inside $(...), <(...) or backquotes


class Line:
    def __init__(self):
        self.commands = []
        self.control = False   # has a loop, a condition or a { group }


def parse(text):
    return Reader(text).line()


class Reader:
    def __init__(self, text):
        self.text, self.pos = text, 0

    def starts(self, *options):
        return next((option for option in options if self.text.startswith(option, self.pos)), None)

    def line(self):
        line, inner = Line(), []
        self.inner = inner
        depth, word, pending = 0, None, []
        command, redirect, test, listing = Command(0), None, False, False
        text = self.text

        def end_word():
            nonlocal word, redirect, test, listing, command
            if word is None:
                return
            done, word = word, None
            if redirect:
                command.redirects.append((redirect, done))
                if redirect in ("<<", "<<-"):
                    pending.append(done)
                redirect = None
                return
            if not command.words and done.raw == done.bare and not test:
                if done.raw in UNSUPPORTED:
                    raise ValueError("unsupported: " + done.raw)
                if done.raw in OPENERS | CLOSERS | LOOPS:
                    line.control = True
                    listing = done.raw in LOOPS
                    return
                if done.raw == "!":
                    return
                if done.raw == "[[":
                    test = True
            if listing:
                return
            command.words.append(done)
            if test and done.raw == "]]":
                test = False

        def end_command(separator):
            nonlocal command, listing
            end_word()
            if redirect:
                raise ValueError("redirection without a target")
            command.after = separator
            if command.words or command.redirects:
                line.commands.append(command)
            listing = False
            command = Command(depth)

        while self.pos < len(text):
            char = text[self.pos]
            if text.startswith("\\\n", self.pos):
                self.pos += 2
            elif char in " \t":
                end_word()
                self.pos += 1
            elif char == "#" and word is None:
                end = text.find("\n", self.pos)
                self.pos = len(text) if end < 0 else end
            elif test and word is None and self.starts("&&", "||", "(", ")", "<", ">"):
                word = Word()
                word.add(self.starts("&&", "||", "(", ")", "<", ">"))
                self.pos += len(word.raw)
                end_word()
            elif self.starts(*SUBSTITUTIONS) or char in "'\"`\\$":
                word = word or Word()
                self.part(word)
            elif self.starts(*REDIRECTS):
                operator = self.starts(*REDIRECTS)
                if word is not None and word.raw.isdigit() and word.raw == word.bare and not redirect:
                    word = None   # the file descriptor
                end_word()
                if redirect:
                    raise ValueError("two redirections in a row")
                redirect = operator
                self.pos += len(operator)
            elif char == "(":
                if word is not None and re.fullmatch(r"[A-Za-z_]\w*\+?=", word.raw):
                    start = self.pos   # an array: name=(a b)
                    self.pos += 1
                    self.until(")")
                    word.add(text[start:self.pos])
                elif word is None and not command.words and not command.redirects:
                    if text.startswith("((", self.pos):
                        raise ValueError("unsupported: ((")
                    depth += 1
                    command.depth = depth
                    self.pos += 1
                else:
                    raise ValueError("unexpected (")
            elif char == ")":
                end_command(")")
                depth -= 1
                if depth < 0:
                    raise ValueError("unexpected )")
                command.depth = depth
                self.pos += 1
            elif self.starts(*SEPARATORS):
                separator = self.starts(*SEPARATORS)
                end_command(separator)
                self.pos += len(separator)
                if separator == "\n":
                    for delimiter in pending:
                        self.heredoc(delimiter)
                    del pending[:]
            else:
                word = word or Word()
                run = ORDINARY.match(text, self.pos)
                word.add(run.group() if run else char)
                self.pos += len(run.group()) if run else 1
        end_command("")
        if depth or pending or test:
            raise ValueError("unterminated command")
        for script in inner:
            line.commands += nested_commands(script)
        return line

    def part(self, word):
        """One quoted, escaped or expanded part of a word."""
        text, start, char = self.text, self.pos, self.text[self.pos]
        if char == "\\":
            word.add(text[start:start + 2], text[start + 1:start + 2], quoted=True, live=False)
            self.pos += 2
        elif char == "'":
            self.pos = self.find("'", start + 1) + 1
            word.add(text[start:self.pos], text[start + 1:self.pos - 1], quoted=True, live=False)
        elif text.startswith("$'", start):
            self.pos += 2
            while self.pos < len(text) and text[self.pos] != "'":
                self.pos += 2 if text[self.pos] == "\\" else 1
            self.pos += 1
            if self.pos > len(text):
                raise ValueError("unterminated $'")
            word.ansi = True
            word.add(text[start:self.pos], text[start + 2:self.pos - 1], quoted=True, live=False)
        elif char == '"' or text.startswith('$"', start):
            self.pos += 1 if char == '"' else 2
            content, live = "", '"'
            while self.pos < len(text) and text[self.pos] != '"':
                if text[self.pos] == "\\":
                    content += text[self.pos + 1:self.pos + 2]
                    live += "\0"
                    self.pos += 2
                    continue
                begin = self.pos
                if self.starts("$(", "`", "${"):
                    self.expansion()
                else:
                    self.pos += 1
                content += text[begin:self.pos]
                live += text[begin:self.pos]
            self.pos += 1
            if self.pos > len(text):
                raise ValueError("unterminated double quote")
            word.raw += text[start:self.pos]
            word.text += content
            word.bare += "\0"
            word.live += live + '"'
        elif self.starts("$(", "<(", ">(", "`", "${"):
            self.expansion()
            word.add(text[start:self.pos], quoted=True)
        else:
            word.add(char)
            self.pos += 1

    def expansion(self):
        """Skip $(...), $((...)), <(...), >(...), `...` or ${...}, and keep the commands inside for later."""
        start = self.pos
        if self.text[start] == "`":
            self.pos += 1
            while self.pos < len(self.text) and self.text[self.pos] != "`":
                self.pos += 2 if self.text[self.pos] == "\\" else 1
            self.pos += 1
            if self.pos > len(self.text):
                raise ValueError("unterminated backquote")
            self.inner.append(self.text[start + 1:self.pos - 1])
            return
        arithmetic = self.text.startswith("$((", start)
        self.pos += 2
        self.until("}" if self.text[start + 1] == "{" else ")")
        if self.text[start + 1] == "(" and not arithmetic:
            self.inner.append(self.text[start + 2:self.pos - 1])

    def until(self, closer):
        """Move past the closer that matches an opener just read, skipping quoted and nested parts."""
        opener, depth = {")": "(", "}": "{"}[closer], 0
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if self.text.startswith("<<", self.pos) and closer == ")" and not self.text.startswith("<<<", self.pos):
                self.skip_heredoc()
            elif char in "'\"`\\" or self.starts("$(", "${", "$'"):
                outer, self.inner = self.inner, []   # read again when the substitution itself is parsed
                self.part(Word())
                self.inner = outer
            elif char == closer:
                self.pos += 1
                if not depth:
                    return
                depth -= 1
            else:
                depth += char == opener
                self.pos += 1
        raise ValueError("unterminated " + opener)

    def skip_heredoc(self):
        """A here-document inside a substitution: its body may hold quotes and parentheses that mean nothing."""
        found = re.compile(r"<<-?[ \t]*(\\?[\w.-]+|'[^'\n]*'|\"[^\"\n]*\")").match(self.text, self.pos)
        end_of_line = self.text.find("\n", self.pos)
        if not found or end_of_line < 0:
            self.pos += 2   # a shift in arithmetic
            return
        rest = self.text[found.end():end_of_line]
        if rest.strip():
            raise ValueError("text after a here-document operator in a substitution")
        self.pos = end_of_line + 1
        delimiter = Word()
        delimiter.text = found.group(1).strip("'\"\\")
        self.heredoc(delimiter)

    def heredoc(self, delimiter):
        while self.pos < len(self.text):
            end = self.text.find("\n", self.pos)
            end = len(self.text) if end < 0 else end
            body, self.pos = self.text[self.pos:end], min(end + 1, len(self.text))
            if body.lstrip("\t") == delimiter.text:
                return
        raise ValueError("here-document without its last line")

    def find(self, char, start):
        found = self.text.find(char, start)
        if found < 0:
            raise ValueError("unterminated " + char)
        return found


def nested_commands(script):
    try:
        commands = parse(script).commands
    except ValueError:
        return []
    for command in commands:
        command.nested = True
    return commands
