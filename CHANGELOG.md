# Changelog

## 0.1.0

First version, checked against Claude Code 2.1.354 (Linux) and 2.1.356 (macOS).

- Explains why a command in `sandbox.excludedCommands` stayed in the sandbox, or refuses the call before it runs.
- Tells a worktree session locked by a `cd` how to unlock itself.
- Removes the empty files that a killed session's sandbox leaves in a project (Linux), when no other session is open there.
