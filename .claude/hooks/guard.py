#!/usr/bin/env python3
"""Runs before Claude's commands. Blocks pushes to main and showing .env files; asks before a merge.

It catches slips, not a determined workaround. Check it with: python3 .claude/hooks/guard.py --test
"""

import json
import os
import re
import shlex
import subprocess
import sys

PUSH = "Blocked: main is what goes live. Push your own branch and open a pull request."
ENV = (
    "Blocked: that file holds secret keys. Check that a key exists by its name, never by its value."
)
MERGE = "Merging puts this live. Say yes only if you asked for this pull request to be merged."
MAIN = {"main", "master"}
SHOWS = set(
    "cat less more head tail bat nl tac strings xxd od base64 cut sort cp scp rsync curl".split()
)
FINDS = {"grep", "egrep", "rg", "sed", "awk", "jq"}  # their first plain word is a pattern
SKIP = {"sudo", "command", "time", "nohup", "env", "then", "do", "else", "!", "{", "if", "while"}


def is_env(path):
    name = os.path.basename(str(path).lstrip("@<"))
    return name.endswith(".env") or (name.startswith(".env.") and name != ".env.example")


def git(where, *args):
    run = subprocess.run(["git", "-C", where, *args], capture_output=True, text=True)
    return run.stdout.strip()


def on_main(where):
    now = git(where, "branch", "--show-current")
    target = git(where, "rev-parse", "--abbrev-ref", "@{push}").rpartition("/")[2]
    return now in MAIN or target in MAIN


def parts(text):
    """Split a shell line into commands, each a list of words. Text fed to a file is left out."""
    text = re.sub(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n.*?^\s*\3\s*$", r"\1", text, flags=re.S | re.M)
    text = re.sub(r"^\s*#.*$", "", text.replace("\\\n", " "), flags=re.M).replace("`", "\n")
    lex = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        words = list(lex)
    except ValueError:  # an unclosed quote: fall back to plain words
        words = re.findall(r"\n|[;&|()]+|[^\s;&|()]+", text)
    found, now = [], []
    for word in [*words, ";"]:
        if word and set(word) <= set("();|&\n"):
            while now and (now[0] in SKIP or re.match(r"\w+=", now[0])):
                now.pop(0)
            if now:
                found.append(now)
            now = []
        else:
            now.append(word)
    return found


def check_push(words, where):
    plain, skip = [], False
    for i, word in enumerate(words):
        if set(word) & set("<>"):
            plain = plain[:-1] if i and words[i - 1].isdigit() else plain
            break
        if skip or word.startswith("-"):
            if not skip and word in ("--all", "--mirror", "--branches"):
                return PUSH
            skip = not skip and word in ("-o", "--push-option", "--repo")
            continue
        plain.append(word)
    for ref in plain[1:]:
        ref = ref.lstrip("+").rpartition(":")[2].removeprefix("refs/heads/")
        if ref in MAIN or ((ref == "HEAD" or "$" in ref) and on_main(where)):
            return PUSH
    return PUSH if len(plain) < 2 and on_main(where) else None


def check_shell(text, where):
    ask = None
    for words in parts(text):
        name, rest = os.path.basename(words[0]), words[1:]
        if name == "cd" and rest:
            where = os.path.join(where, os.path.expanduser(rest[0]))
        elif name in ("bash", "sh", "zsh") and "-c" in rest[:-1]:
            verdict = check_shell(rest[rest.index("-c") + 1], where)
            if verdict and verdict[0] == "deny":
                return verdict
            ask = ask or verdict
        elif name == "git":
            here = where
            while rest and rest[0].startswith("-"):
                if rest[0] == "-C":
                    here = os.path.join(where, os.path.expanduser(rest[1]))
                rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
            if rest[:1] == ["push"] and check_push(rest[1:], here):
                return "deny", PUSH
            if rest[:1] == ["add"] and any(map(is_env, rest)):
                return "deny", ENV
        elif name == "gh" and (
            rest[:2] == ["pr", "merge"] or any(re.search(r"pulls/\d+/merge", w) for w in rest)
        ):
            ask = "ask", MERGE
        elif name in SHOWS | FINDS:
            files = [w for w in rest if not w.startswith("-")][1 if name in FINDS else 0 :]
            if any(map(is_env, files)):
                return "deny", ENV
    return ask


def check(call):
    tool, given = call.get("tool_name", ""), call.get("tool_input") or {}
    if tool == "Bash":
        return check_shell(given.get("command", ""), call.get("cwd") or ".")
    if tool.startswith("mcp__"):
        if "merge" in tool:
            return "ask", MERGE
        return ("deny", PUSH) if given.get("branch") in MAIN else None
    return ("deny", ENV) if is_env(given.get("file_path") or given.get("path") or "") else None


def test():
    import tempfile

    with tempfile.TemporaryDirectory() as top:
        for name in ("main", "claude/work"):
            git(top, "init", "-q", "-b", name, os.path.join(top, name.rpartition("/")[2]))
        on, off = os.path.join(top, "main"), os.path.join(top, "work")
        cases = [
            ("deny", off, "git push origin main"),
            ("deny", off, "npm test && git push -f origin HEAD:main 2>&1 | tail -3"),
            ("deny", off, "git push origin +claude/work:refs/heads/main"),
            ("deny", off, "git push --all"),
            ("deny", off, 'bash -c "git push origin main"'),
            ("deny", on, "git push"),
            ("deny", on, "git push -u origin HEAD 2>&1"),
            ("deny", off, f"cd {on} && git push origin"),
            ("deny", off, f"git -C {on} push"),
            ("deny", off, "cat .env"),
            ("deny", off, "grep KEY ./.env | head"),
            ("deny", off, "git add -f .env"),
            ("deny", off, 'head -2 "$HOME/My Work/keys.env"'),
            ("ask", off, "gh pr merge 30 --merge"),
            ("ask", off, "gh api -X PUT repos/a/b/pulls/30/merge"),
            (None, off, "git push"),
            (None, off, "git push -u origin claude/work"),
            (None, off, "git push origin claude/main-menu"),
            (None, off, "git push origin roblox-data"),
            (None, on, "git push origin claude/work"),
            (None, off, "git fetch origin main && git merge origin/main"),
            (None, off, "git commit -m 'never\ngit push origin main'"),
            (None, off, "cat > notes.md <<'EOF'\ngit push origin main\nEOF"),
            (None, off, "grep -n .env .gitignore"),
            (None, off, "cat .env.example"),
            (None, off, "set -a; source .env; set +a; npm test"),
            (None, off, "uv run --env-file .env pytest -q"),
            (None, off, "gh pr list"),
        ]
        calls = [(w, "Bash", {"command": c}, d) for w, d, c in cases]
        calls += [
            ("deny", "Read", {"file_path": "/x/.env"}, off),
            ("deny", "Write", {"file_path": "/x/.env.local"}, off),
            ("deny", "Grep", {"pattern": "KEY", "path": "/x/.env"}, off),
            ("ask", "mcp__github__merge_pull_request", {"pullNumber": 30}, off),
            ("deny", "mcp__github__push_files", {"branch": "main"}, off),
            (None, "mcp__github__push_files", {"branch": "claude/work"}, off),
            (None, "Read", {"file_path": "/x/environment.py"}, off),
        ]
        wrong = 0
        for want, tool, given, cwd in calls:
            got = check({"tool_name": tool, "tool_input": given, "cwd": cwd})
            if (got and got[0]) != want:
                wrong += 1
                print("WRONG", given, "wanted", want, "got", got)
    print(f"{len(calls) - wrong} of {len(calls)} checks right")
    return 1 if wrong else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        sys.exit(test())
    verdict = check(json.load(sys.stdin))
    if verdict and verdict[0] == "deny":
        print(verdict[1], file=sys.stderr)
        sys.exit(2)
    if verdict:
        answer = {"permissionDecision": "ask", "permissionDecisionReason": verdict[1]}
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **answer}}))
