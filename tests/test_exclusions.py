"""The exclusion rules, checked against what Claude Code did with each shape (measure/results)."""
import glob
import json
import os
import unittest

from papercuts import exclusions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Shapes that stay in the sandbox and that the hook says nothing about: a command name that comes from a variable, and
# syntax the reader does not take on. Silence is the safe side, so they are listed only to notice a change.
SILENT = {'"$PROBE_BIN" a', "$PROBE_BIN a", "P=probe; $P a", "time -p probe a", "stdbuf -o L probe a", "probe a \\",
          "case x in x) probe a;; esac", "f() { probe a; }; f", "((1)) && probe a"}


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
        self.assertGreater(count, 250)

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
            "git -C /x push": ("git", "-C"),
            "git --git-dir=/x push": ("git", "--git-dir"),
            "AWS_PROFILE=x probe a": ("variable", "AWS_PROFILE="),
            "sudo probe a": ("wrapper", "sudo"),
            "bash -lc 'probe a'": ("wrapper", "bash -c"),
            "/usr/bin/probe a": ("path", "/usr/bin/probe"),
            "probe {a,b}": ("braces", "{a,b}"),
            "probe -t =name": ("equals", "=name"),
            "x=$(probe a)": ("substitution", ""),
            'git commit -m "use `x`"': ("substitution", ""),
        }.items():
            with self.subTest(text=text):
                self.assertIn(reason, analyse(text)[0].reasons)

    def test_commands_that_are_not_excluded_are_left_alone(self):
        for text in ("ls | wc -l", "cd x && make", "echo 'probe a | tail'", "npm test > log", "ssh host 'cd x; probe a'",
                     "python3 - <<'EOF'\nprobe a | b\nEOF", "echo probe", "", "   ", "# probe a | b"):
            with self.subTest(text=text):
                self.assertEqual(analyse(text), (None, False))

    def test_what_it_cannot_read_is_left_alone(self):
        for text in ("probe 'a", 'probe "a', "probe $(a", "probe a |& (", "probe a )", "cat <<EOF\nprobe a", "probe `a",
                     "case x in x) probe a | b;; esac", "probe ${a", "probe a >"):
            with self.subTest(text=text):
                self.assertEqual(analyse(text), (None, False))

    def test_the_line_after_a_heredoc_is_a_command(self):
        self.assertIn(("other", "cat"), analyse("cat > f <<EOF\nx\nEOF\nprobe a")[0].reasons)

    def test_no_entries(self):
        self.assertEqual(exclusions.analyse("probe a | b", []), (None, False))

    def test_messages_read_as_sentences(self):
        for text in ("cd x && probe a | head > out", "FOO=1 probe {a,b}", "probe $'a'"):
            finding = analyse(text)[0]
            for message in (exclusions.explain(finding), exclusions.refuse(finding)):
                self.assertNotIn("{detail}", message)
                self.assertTrue(message.startswith("`probe` is in sandbox.excludedCommands"))
                self.assertLess(len(message), 900)


class EntriesTest(unittest.TestCase):
    def test_entry_syntax(self):
        for entry, text, expected in (("docker *", "docker", True), ("docker *", "docker ps", True),
                                      ("docker *", "dockerd", False), ("docker", "docker ps", False),
                                      ("docker:*", "docker ps", True), ("npm run *:e2e", "npm run web:e2e", True),
                                      ("npm run *:e2e", "npm run web", False), ("a.b *", "axb c", False)):
            with self.subTest(entry=entry, text=text):
                self.assertEqual(bool(exclusions.compile_entry(entry).fullmatch(text)), expected)


class TmpdirTest(unittest.TestCase):
    def test_only_where_the_shell_expands_it_outside_the_sandbox(self):
        for text in ('git commit -F "$TMPDIR/m"', "git commit -F $TMPDIR/m", "probe ${TMPDIR:-/tmp}/m"):
            self.assertEqual(analyse(text), (None, True), text)
        for text in ("probe '$TMPDIR'", "probe \\$TMPDIR", 'probe "\\$TMPDIR"', "probe $TMPDIRS", "cat $TMPDIR/m"):
            self.assertEqual(analyse(text), (None, False), text)
        self.assertEqual(analyse("probe $TMPDIR/m | cat")[1], False)   # stays inside: another note


if __name__ == "__main__":
    unittest.main()
