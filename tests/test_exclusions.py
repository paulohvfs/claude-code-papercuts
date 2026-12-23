"""The exclusion rules, checked against what Claude Code did with each shape (measure/results)."""
import glob
import json
import os
import time
import unittest

from papercuts import exclusions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Shapes that stay in the sandbox and that the hook says nothing about: a command name that comes from a variable, a brace
# that is not an expansion, and syntax the reader does not take on. Silence is the safe side, so they are listed only to
# notice a change.
SILENT = {'"$PROBE_BIN" a', "$PROBE_BIN a", "time -p probe a", "stdbuf -o L probe a", "probe a \\",
          "time -p (probe a)", "((1)) && probe a",
          "probe {a,b", "probe {a..b", "probe {a,b\\}", "probe {a\\,b}", 'probe {"a,b"}', 'probe {"a"}', "probe {'a'}",
          'probe a{"b"', "probe {${HOME:-a,b}}"}


def analyse(text, *entries):
    return exclusions.analyse(text, entries or ["probe *", "git *"])


class MeasuredTest(unittest.TestCase):
    def groups(self):
        for path in sorted(glob.glob(os.path.join(ROOT, "measure", "results", "*.json"))):
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            for group in data["groups"]:
                yield data["platform"], group["excluded"], group["shapes"]

    def test_never_says_inside_about_a_shape_that_left_the_sandbox(self):
        count = 0
        for platform, excluded, shapes in self.groups():
            for shape, where in shapes.items():
                if where == "outside":
                    count += 1
                    with self.subTest(platform=platform, excluded=excluded, shape=shape):
                        self.assertIsNone(analyse(shape, *excluded)[0])
        self.assertGreater(count, 350)

    def test_explains_every_other_shape_with_the_usual_entries(self):
        for platform, excluded, shapes in self.groups():
            for shape, where in shapes.items():
                if excluded == ["probe *", "git *"] and where == "inside" and shape not in SILENT:
                    with self.subTest(platform=platform, shape=shape):
                        self.assertIsNotNone(analyse(shape)[0])


class ReasonsTest(unittest.TestCase):
    def test_the_reason_names_what_to_change(self):
        for text, reason in {
            "cd sub && probe a": ("directory", "cd"),
            "probe a | head -5": ("other", "head"),
            "probe a > out.txt": ("redirect", "> out.txt"),
            "probe a 2>/dev/null": ("redirect", "> /dev/null"),
            "git -C /x push": ("git-folder", "-C"),
            "git --git-dir=/x push": ("git-folder", "--git-dir"),
            "git --no-pager -c a=b -C /x log": ("git-option", "-c"),
            "probe -f - < in.sql": ("input", "< in.sql"),
            "probe a < /dev/null": ("redirect", "< /dev/null"),
            "probe <<'EOF'\nx\nEOF": ("input", "<< 'EOF'"),
            "cat in.sql | sort | probe": ("input", "cat |"),
            "cat a; cat b | probe | head": ("other", "head"),
            "AWS_PROFILE=x probe a": ("variable", "AWS_PROFILE="),
            "sudo probe a": ("wrapper", "sudo"),
            "bash -lc 'probe a'": ("wrapper", "bash -c"),
            "/usr/bin/probe a": ("path", "/usr/bin/probe"),
            "P=probe; $P a": ("expansion", "$P"),
            'P=/x/probe Q=1\n"${P}" a': ("path", "/x/probe"),
            "probe {a,b}": ("braces", "{a,b}"),
            "probe -t =name": ("equals", "=name"),
            "x=$(probe a)": ("substitution", ""),
            'git commit -m "use `x`"': ("substitution", ""),
            "for i in 1 2; do s=$(probe a); case $s in ok|no) break;; esac; sleep 9; done": ("substitution", ""),
        }.items():
            with self.subTest(text=text):
                self.assertIn(reason, analyse(text)[0].reasons)

    def test_only_what_feeds_the_command_is_its_input(self):
        self.assertEqual(list(analyse("cat a; cat b | probe | head")[0].reasons),
                         [("other", "cat"), ("input", "cat |"), ("other", "head")])

    def test_every_reason_is_given_at_once(self):
        """fixing what the note says has to be enough"""
        text = "cd x && FOO=1 BAR=2 probe {a,b} > y | head"
        message = exclusions.explain(analyse(text)[0])
        for detail in ("`cd`", "`FOO=`, `BAR=`", "`{a,b}`", "`> y`", "`head`", "(5)"):
            self.assertIn(detail, message)
        message = exclusions.explain(analyse("a; b; c; d; e; probe")[0])
        self.assertIn("also runs `a`, `b`, `c`, `…`, which", message)
        self.assertNotIn("(1)", message)

    def test_a_subagent_is_not_told_to_use_cd(self):
        for text in ("cd x && probe a", "git -C x push"):
            finding = analyse(text)[0]
            self.assertIn("in a call of its own first", exclusions.explain(finding))
            for message in (exclusions.explain(finding, True), exclusions.refuse(finding, True)):
                self.assertNotIn("in a call of its own first", message)
                self.assertIn("does not carry over", message)

    def test_the_time_grows_with_the_length_of_the_command_and_no_faster(self):
        def cost(text):
            started = time.process_time()
            analyse(text, "probe *", "*probe*a*zzz*")
            return time.process_time() - started

        for name, make in {"list": lambda size: "probe {" + "src/a.js," * (size // 9), "dots": lambda size: "probe {" + "." * size,
                           "braces": lambda size: "probe " + "{" * size, "words": lambda size: "probe a " * (size // 8),
                           "commands": lambda size: "; ".join("c%d" % i for i in range(size // 8)) + "; probe"}.items():
            with self.subTest(name=name):
                short, long = (min(cost(make(size)) for _ in range(3)) for size in (20000, 80000))
                self.assertLess(long, 10 * short)   # 4 times the text, 16 times the time when it is quadratic

    def test_commands_that_are_not_excluded_are_left_alone(self):
        for text in ("ls | wc -l", "cd x && make", "echo 'probe a | tail'", "npm test > log", "ssh host 'cd x; probe a'",
                     "python3 - <<'EOF'\nprobe a | b\nEOF", "echo probe", "", "   ", "# probe a | b"):
            with self.subTest(text=text):
                self.assertEqual(analyse(text), (None, False))

    def test_a_lookup_does_not_run_the_command(self):
        for text in ("command -v probe", "command -V probe >/dev/null", "command -pv probe | head", "x=$(command -v probe)",
                     "type probe | head"):
            with self.subTest(text=text):
                self.assertEqual(analyse(text), (None, False))
        self.assertEqual(analyse("command -v probe && probe a")[0].reasons, {("other", "command"): True})

    def test_a_loop_a_case_or_a_function_is_read_to_the_end(self):
        for text in ("case x in x) probe a;; esac", "case x in (x) probe a;; esac", "case x in esac; probe a",
                     "case $x in\n  # one\n  a|b) ls ;;\n  'c d' | *\")\"*) probe a\n  ;;\nesac",
                     "case x in a) ls;& b) ls;;& c) probe a; esac", "case x in x) case y in y) ls;; esac;; z) probe a;; esac",
                     "(case x in x) ls;; esac); probe a", "f() { probe a; }", "f () { probe a; }; f", "f() ( probe a ); f",
                     "function f { probe a; }", "function f() { probe a; }", "f()\n{\n  probe a\n}", "f() { ls; }; probe a",
                     "time (probe a)", "time { probe a; }", "! (probe a)"):
            with self.subTest(text=text):
                self.assertEqual(list(key for key, _ in analyse(text)[0].reasons if key != "other"), ["group"])

    def test_a_variable_is_read_only_when_its_value_is_known(self):
        for text in ("$P a", "P=$(ls); $P a | b", "P='probe x'; $P a", "P=probe; P=ls; $P a", "P=probe; ls $P a", "P=probe $P a",
                     "P=probe; '$P' a", "P=probe; $PX a"):
            self.assertEqual(analyse(text), (None, False), text)

    def test_a_function_with_the_name_of_the_command_is_not_the_command(self):
        for text in ("probe() { echo a; }; probe a", "function probe { echo a; }; probe a; x=$(probe b)"):
            self.assertEqual(analyse(text), (None, False), text)

    def test_what_it_cannot_read_is_left_alone(self):
        for text in ("probe 'a", 'probe "a', "probe $(a", "probe a |& (", "probe a )", "cat <<EOF\nprobe a", "probe `a",
                     "probe ${a", "probe a >", "case x in x) probe a | b", "case x in x) probe a | b;;", "case x; probe a | b",
                     "case x in @(x|y)) probe a | b;; esac", "probe a | b;; ls", "probe a | b; esac",
                     "x=$(case x in x) probe a;; esac)", "case x in x) cat <<E;;\nE\nesac; probe a | b"):
            with self.subTest(text=text):
                self.assertEqual(analyse(text), (None, False))

    def test_the_line_after_a_heredoc_is_a_command(self):
        self.assertIn(("other", "cat"), analyse("cat > f <<EOF\nx\nEOF\nprobe a")[0].reasons)

    def test_a_call_is_refused_only_when_it_is_surely_about_the_excluded_command(self):
        """`command X` is a way to ask for the sandbox, and a path may be another program with the same name"""
        for text, refused in {"probe a | head": True, "sudo probe a": True, "command probe a": False,
                              "cd x && command probe a > y": False, "./bin/probe a": False, "../x/bin/probe a | head": False,
                              "command probe a; probe b": True, "./bin/probe a && probe b": True}.items():
            with self.subTest(text=text):
                self.assertEqual(analyse(text)[0].certain, refused)
        self.assertIn("put `command` in front", exclusions.refuse(analyse("git -C x log")[0]))

    def test_no_entries(self):
        self.assertEqual(exclusions.analyse("probe a | b", []), (None, False))

    def test_messages_read_as_sentences(self):
        for text in ("cd x && probe a | head > out", "FOO=1 probe {a,b}", "probe $'a'", "probe < x"):
            finding = analyse(text)[0]
            for message in (exclusions.explain(finding), exclusions.refuse(finding)):
                self.assertNotIn("{detail}", message)
                self.assertTrue(message.startswith("`probe` is in sandbox.excludedCommands"))
                self.assertLess(len(message), 1200)


class EntriesTest(unittest.TestCase):
    def test_entry_syntax(self):
        for entry, text, expected in (("docker *", "docker", True), ("docker *", "docker ps", True),
                                      ("docker *", "dockerd", False), ("docker", "docker ps", False),
                                      ("docker:*", "docker ps", True), ("npm run *:e2e", "npm run web:e2e", True),
                                      ("npm run *:e2e", "npm run web", False), ("a.b *", "axb c", False),
                                      ("a * b *", "a x b", False), ("a * b *", "a x b c", True), ("a*a", "a", False),
                                      ("*a*b", "xaxb", True), ("*a*b", "xb", False), ("a *:*", "a b", False)):
            with self.subTest(entry=entry, text=text):
                self.assertEqual(exclusions.covers(entry, text), expected)


class TmpdirTest(unittest.TestCase):
    def test_only_where_the_shell_expands_it_outside_the_sandbox(self):
        for text in ('git commit -F "$TMPDIR/m"', "git commit -F $TMPDIR/m", "probe ${TMPDIR:-/tmp}/m"):
            self.assertEqual(analyse(text), (None, True), text)
        for text in ("probe '$TMPDIR'", "probe \\$TMPDIR", 'probe "\\$TMPDIR"', "probe $TMPDIRS", "cat $TMPDIR/m"):
            self.assertEqual(analyse(text), (None, False), text)
        self.assertEqual(analyse("probe $TMPDIR/m | cat")[1], False)   # stays inside: another note


if __name__ == "__main__":
    unittest.main()
