# Changelog

What changed for people who use the plugin. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## [0.1.1] - 2026-12-23

### Fixed

- `command -v docker` and `command -V docker` only look a command up, and are no longer taken for a call to it.
- With `exclusion_hint` set to `refuse`, a call can be kept in the sandbox on purpose by writing `command docker …`, and the
  refusal says so. A program written with its path is no longer refused, because it may be another one with the same name.
  Both are still explained when they fail.
- Commands with a `case`, a function, `time (…)`, or a command name from a variable that the same call sets are now read.
  Before, nothing was said about them.

## [0.1.0] - 2026-12-23

First version, checked against Claude Code 2.1.354 (Linux) and 2.1.356 (macOS).

### Added

- When a command in `sandbox.excludedCommands` ran in the sandbox and failed, Claude is told why it stayed there. With
  `exclusion_hint` set to `refuse`, the call is stopped before it runs.
- When a `cd` locks a worktree session, Claude is told how to unlock it.
- On Linux, the empty files that a killed session's sandbox left in a project are removed when a session starts there and no
  other one is open.

[0.1.1]: https://github.com/paulohvfs/claude-code-papercuts/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/paulohvfs/claude-code-papercuts/releases/tag/v0.1.0
