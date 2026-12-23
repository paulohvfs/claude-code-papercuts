<p align="center">
  <img src=".claude-plugin/icon.png" alt="A page with a terminal prompt, a cut, and a bandage over it" width="140" />
</p>

<h1 align="center">claude-code-papercuts</h1>

A Claude Code plugin with hooks for three small failures. None of them says what really happened, so Claude goes after
the wrong cause: it restarts a Docker that was running, or debugs a TLS error that was the sandbox.

Each one has an open issue. The plugin is a stopgap: when the issue is fixed, turn that hook off or uninstall it.

| | Symptom | What the plugin does |
|---|---|---|
| [1](#1-an-excluded-command-that-stays-in-the-sandbox) | A command listed in `sandbox.excludedCommands` still runs inside the sandbox | Tells Claude why, after the call fails, and how to write it |
| [2](#2-a-cd-that-locks-a-worktree-session) | After one `cd`, a worktree session refuses every Bash call, `pwd` included | Tells Claude how to unlock the session |
| [3](#3-empty-files-left-by-a-killed-sandbox-linux) | Empty read-only files in the project, and `git config` fails with `could not lock config file` | Removes them when a session starts, if no other session is open there |

Reproduced on Claude Code 2.1.354 (Linux) and 2.1.356 (macOS).

## Install

```
claude plugin install papercuts --marketplace paulohvfs/claude-code-papercuts
```

It needs `python3` (3.9 or later) in the `PATH`, on macOS, Linux or WSL. There is nothing else to install. The hooks read
your Claude Code settings files and send nothing anywhere.

## The failures

### 1. An excluded command that stays in the sandbox

With `"excludedCommands": ["docker *"]`, `docker ps` leaves the sandbox. All of these stay inside:

```
docker ps > out.txt                   a redirection (2>&1 is fine)
docker ps | head                      head is not excluded
cd app && docker ps                   a cd in the same call
docker exec -i db psql < dump.sql     a redirection too, and so is `cat dump.sql | docker …`
DOCKER_HOST=x docker ps               most variables in front of the command
docker inspect $(docker ps -q)        a substitution, even when all of it is excluded
(docker ps)                           a subshell, a loop, an if
git -C app push                       an option before the git subcommand, with "git *" excluded
```

The command then fails with its own error: the daemon is not running, the certificate is not valid, a password is
needed. Nothing says that the exclusion did not apply, or why. (On macOS, recent versions do list some of what the sandbox
blocked.) See
[#95532](https://github.com/anthropics/claude-code/issues/95532),
[#95455](https://github.com/anthropics/claude-code/issues/95455) and
[#103677](https://github.com/anthropics/claude-code/issues/103677).

When such a call fails, or succeeds with output that looks like a sandbox error, Claude gets a note:

> `docker` is in sandbox.excludedCommands, but this call ran inside the sandbox because it redirects with `> out.txt`.
> To run it outside, drop the redirection (`2>&1` is fine) and write the file in another call.

For some calls there is no other form: a command that only reads stdin, or git in a folder outside the project. The note
says so.

The call is not blocked, because many of them work inside the sandbox. If yours never do, set `exclusion_hint` to
`refuse` and the call is stopped before it runs, with the same note. Two kinds still run: `command docker ps`, which is how
to ask for the sandbox on purpose, and a program written with its path, which may be another one with the same name.

It also warns when an excluded command uses `$TMPDIR`, which outside the sandbox is a different folder from the one
sandboxed commands write to.

### 2. A cd that locks a worktree session

A session started with `--worktree` or `EnterWorktree` may not run commands in the main checkout or in another worktree.
Normally a `cd` there is undone after the call. When the folder is inside an additional directory
(`permissions.additionalDirectories`, `--add-dir`), it is not undone, and from then on every Bash call is refused, including
the `cd` back ([#101160](https://github.com/anthropics/claude-code/issues/101160)).

There is a way out, and the refusal does not mention it: calling `EnterWorktree` with the `path` of the worktree. The plugin
tells Claude that on the first refused call.

### 3. Empty files left by a killed sandbox (Linux)

To protect a path that does not exist, the sandbox creates an empty file and mounts over it. A session killed with SIGKILL
(out of memory, `kill -9`, a closed container) never removes them, and later sessions keep them
([#81602](https://github.com/anthropics/claude-code/issues/81602)). You find `.bashrc`, `.mcp.json` or `.claude/agents` as
empty files in `git status`. `.git/config.lock` is the worst: every `git config` and `git push -u` fails until someone
deletes it.

When a session starts, the plugin removes them from the folder it starts in and says so. A file goes only if it has one of
the known names, is empty, is read-only (mode 0444), belongs to you, is older than 15 seconds and is not tracked by git.

Deleting one that is in use would take the protection away from the command that is running, so a file also stays when it is
mounted in a sandbox, or when another Claude Code session is open in the same folder. In that case the plugin tells you that
it found them.

## Options

Set them with `/plugin`, or on install with `--config exclusion_hint=refuse`.

| Option | Default | |
|---|---|---|
| `exclusion_hint` | `explain` | `explain` after the failure, `refuse` before the call runs, or `off` |
| `worktree_hint` | `true` | Failure 2 |
| `leftover_cleanup` | `true` | Failure 3 |

## Limits

- Hooks are not told the sandbox settings in effect
  ([#113778](https://github.com/anthropics/claude-code/issues/113778)), so the plugin reads the settings files. It does not
  see `claude --settings`, a macOS configuration profile or settings from an admin console. If one of those turns the sandbox
  off or on, the note about failure 1 can be missing or wrong: set `exclusion_hint` to `off` there.
- When it is not sure how a command line reads, it says nothing. A command name from a variable that the call itself does
  not set is one of those.
- Each Bash call starts two short Python processes: 40 to 100 ms in total, depending on the machine and its Python.
- The cleanup sees the sessions and sandboxes that `/proc` shows to your user. If the same project is open both in a container
  and outside it, or by two users, set `leftover_cleanup` to `false`.
- It does not clean your home folder, the additional directories, or files for paths in your own `Edit(...)` deny rules, such
  as an empty `.env`. Delete those by hand.
- If something goes wrong in a hook, it stays silent and the session goes on. `PAPERCUTS_DEBUG=1` shows the error.

## Measuring again

The rules come from running Claude Code, not from its documentation. `measure/fake_api.py` stands in for the API and makes
Claude Code run an exact list of commands: no model, no key, no cost. The tables in `measure/results` say, for about 580
ways of writing a command, whether it ran inside or outside the sandbox, and the unit tests hold the hook to them.

```
python3 -m unittest discover -s tests -t .   # the hooks against the recorded tables
python3 measure/exclusions.py --update       # measure the table again with your Claude Code, and print what changed
python3 measure/exclusions.py --add 'git x'  # add a shape to the table, with git and a command called probe excluded
python3 measure/plugin.py                    # install the plugin in a throwaway configuration and run real sessions
python3 measure/sessions.py worktree         # failure 2 without the plugin (`leftovers` for failure 3)
```

If `--update` prints `inside -> outside`, Claude Code has fixed part of failure 1. Please open an issue.

## Changes

See [CHANGELOG.md](CHANGELOG.md) for what changed in each version.

## License

MIT
