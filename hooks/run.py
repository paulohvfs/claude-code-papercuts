#!/usr/bin/env python3
"""Entry point of every hook in this plugin: reads the event from stdin and answers in JSON, or says nothing.

Whatever goes wrong here must not get in the way of the session: an error ends with status 0 and no answer.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def option(name, default):
    return (os.environ.get("CLAUDE_PLUGIN_OPTION_" + name.upper()) or default).strip().lower()


def answer(event, **fields):
    print(json.dumps({"hookSpecificOutput": dict(fields, hookEventName=event)}))


def deny(reason):
    answer("PreToolUse", permissionDecision="deny", permissionDecisionReason=reason)


def before(event, settings, text):
    from papercuts import exclusions
    if option("exclusion_hint", "explain") != "refuse" or event["tool_input"].get("dangerouslyDisableSandbox"):
        return
    finding, tmpdir = exclusions.analyse(text, settings().excluded_commands())
    if finding and finding.certain:
        deny(exclusions.refuse(finding, bool(event.get("agent_id"))))
    elif tmpdir:
        deny(exclusions.tmpdir_note(sandbox_tmpdir()))


def after(event, settings, text):
    from papercuts import exclusions, worktrees
    name, failed = event["hook_event_name"], event["hook_event_name"] == "PostToolUseFailure"
    error = str(event.get("error") or "")
    if failed and option("worktree_hint", "true") != "false" and not event.get("agent_id"):   # a subagent cannot do it
        way_out = worktrees.recovery(error)
        if way_out:
            return answer(name, additionalContext=way_out)
    if option("exclusion_hint", "explain") == "off" or event["tool_input"].get("dangerouslyDisableSandbox"):
        return
    if failed:
        # `grep` that finds nothing: a status and no output. There is no error to explain.
        worth_it = not event.get("is_interrupt") and len(error.strip().splitlines()) > 1
    else:
        response = event.get("tool_response")
        output = "%s\n%s" % (response.get("stdout"), response.get("stderr")) if isinstance(response, dict) else ""
        worth_it = bool(exclusions.SYMPTOMS.search(output[-20000:]))
    if not worth_it and "TMPDIR" not in text:
        return
    finding, tmpdir = exclusions.analyse(text, settings().excluded_commands())
    if finding and worth_it:
        answer(name, additionalContext=exclusions.explain(finding, bool(event.get("agent_id"))))
    elif tmpdir:
        answer(name, additionalContext=exclusions.tmpdir_note(sandbox_tmpdir()))


def session_start(folders):
    from papercuts import leftovers
    if option("leftover_cleanup", "true") == "false":
        return
    messages = []
    for folder in dict.fromkeys(map(os.path.realpath, folders)):
        removed, kept = leftovers.clean(folder)
        if removed:
            messages.append("removed " + listed(removed, folder))
        if kept:
            messages.append("found %s. Another Claude Code session is open there, so they stay; start a session when it "
                            "is closed and they will be removed" % listed(kept, folder))
    if messages:
        print(json.dumps({"systemMessage": "papercuts: " + "; ".join(messages) + "."}))


def listed(paths, folder):
    names = [os.path.relpath(path, folder) for path in paths]
    return "%d empty files that the sandbox of a killed session left in %s (%s%s)" % (
        len(names), folder, ", ".join(names[:3]), ", …" if len(names) > 3 else "")


def sandbox_tmpdir():
    return "/tmp/claude-%d" % os.getuid()


def main():
    event = json.load(sys.stdin)
    name = event.get("hook_event_name")
    cwd = event.get("cwd") or os.getcwd()
    project = os.environ.get("CLAUDE_PROJECT_DIR") or cwd

    def settings():
        from papercuts.settings import Settings
        return Settings(project)

    if name == "SessionStart":
        return session_start([cwd, project])
    if event.get("tool_name") != "Bash" or not isinstance(event.get("tool_input"), dict):
        return
    text = event["tool_input"].get("command")
    if not isinstance(text, str) or not text.strip():
        return
    if name == "PreToolUse":
        before(event, settings, text)
    elif name in ("PostToolUse", "PostToolUseFailure"):
        after(event, settings, text)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        if os.environ.get("PAPERCUTS_DEBUG"):
            raise
        print("papercuts: %r" % error, file=sys.stderr)
