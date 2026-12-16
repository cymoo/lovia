"""WorkspacePolicy decision tables."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lovia import Verdict
from lovia.workspace import CommandRule, PathRule, WorkspacePolicy
from lovia.workspace.policy import _path_matches, merge_verdicts


# ---------------------------------------------------------------------------
# Command decisions
# ---------------------------------------------------------------------------


def test_default_decision_applies_without_rules() -> None:
    assert WorkspacePolicy(shell_default="ask").decide_command("ls").action == "ask"
    assert WorkspacePolicy(shell_default="allow").decide_command("ls").action == "allow"


def test_allow_shell_false_denies_everything() -> None:
    policy = WorkspacePolicy(allow_shell=False, shell_default="allow")
    assert policy.decide_command("echo hi").action == "deny"


def test_rule_prefix_matches_on_word_boundary() -> None:
    policy = WorkspacePolicy(
        shell_default="ask",
        command_rules=(CommandRule("git push", "deny"), CommandRule("git", "allow")),
    )
    assert policy.decide_command("git status").action == "allow"
    assert policy.decide_command("git push origin main").action == "deny"
    # "git pushx" is not "git push" — falls through to the "git" rule.
    assert policy.decide_command("git pushx").action == "allow"
    assert policy.decide_command("gitx status").action == "ask"


def test_first_matching_rule_wins() -> None:
    policy = WorkspacePolicy(
        command_rules=(CommandRule("rm", "deny"), CommandRule("rm -i", "allow")),
    )
    assert policy.decide_command("rm -i file").action == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git status; rm -rf /",
        "git status && rm -rf /",
        "git status || rm -rf /",
        "git status | rm -rf /",
        "git status & rm -rf /",
    ],
)
def test_compound_commands_take_most_restrictive_decision(command: str) -> None:
    policy = WorkspacePolicy(
        shell_default="ask",
        command_rules=(CommandRule("git", "allow"), CommandRule("rm -rf", "deny")),
    )
    assert policy.decide_command(command).action == "deny"


def test_compound_of_allowed_segments_is_allowed() -> None:
    policy = WorkspacePolicy(
        shell_default="deny",
        command_rules=(CommandRule("echo", "allow"), CommandRule("ls", "allow")),
    )
    assert policy.decide_command("echo hi && ls -la").action == "allow"


def test_unmatched_segment_falls_back_to_default() -> None:
    policy = WorkspacePolicy(
        shell_default="ask", command_rules=(CommandRule("echo", "allow"),)
    )
    assert policy.decide_command("echo hi; curl example.com").action == "ask"


def test_empty_command_uses_default() -> None:
    assert WorkspacePolicy(shell_default="ask").decide_command("   ").action == "ask"


def test_fd_redirections_do_not_split_segments() -> None:
    # `2>&1` / `>&2` / `&>` belong to one segment: without the splitter's
    # lookarounds the stray `1` would drop to shell_default and an allowed
    # `git status 2>&1` would suddenly ask.
    policy = WorkspacePolicy(
        shell_default="ask", command_rules=(CommandRule("git", "allow"),)
    )
    assert policy.decide_command("git status 2>&1").action == "allow"
    assert policy.decide_command("git status >&2").action == "allow"
    assert policy.decide_command("git status &> out.log").action == "allow"
    # A real background `&` still separates segments.
    assert policy.decide_command("git status & curl x").action == "ask"


# ---------------------------------------------------------------------------
# Verdicts: reasons and grant scopes
# ---------------------------------------------------------------------------


def test_ask_rule_verdict_carries_reason_and_pattern_scope() -> None:
    policy = WorkspacePolicy(
        shell_default="allow",
        command_rules=(
            CommandRule("git push", "ask", "Pushes to a remote; not undoable."),
            CommandRule("sudo", "ask", grant=False),
            CommandRule("docker", "ask"),
        ),
    )
    pushed = policy.decide_command("git push origin main")
    assert pushed == Verdict(
        "ask", "Pushes to a remote; not undoable.", ("shell:git push",)
    )
    # grant=False: still asks, but offers nothing to remember.
    assert policy.decide_command("sudo ls") == Verdict(
        "ask", "'sudo' requires approval"
    )
    # No author reason: a generic one is derived from the pattern.
    assert policy.decide_command("docker ps").reason == "'docker' requires approval"


def test_deny_rule_verdict_carries_reason_and_no_scope() -> None:
    policy = WorkspacePolicy(command_rules=(CommandRule("rm -rf", "deny"),))
    verdict = policy.decide_command("rm -rf /")
    assert verdict.action == "deny" and verdict.scopes == ()
    assert verdict.reason == "'rm -rf' is denied by workspace policy"


def test_gray_command_asks_with_the_command_word_as_scope() -> None:
    # The grant on offer is the command word, as shown on the card, and no
    # reason — nothing stands out; an argument the guard cannot vouch for
    # withholds the grant, silently: it asked anyway, so the guard's why is
    # not something the person needs to weigh.
    policy = WorkspacePolicy(shell_default="ask")
    verdict = policy.decide_command("make deploy")
    assert verdict == Verdict("ask", "", ("shell:make",))
    for cmd in ("make *", "FOO=1 make", "make -o x"):
        assert policy.decide_command(cmd) == Verdict("ask", ""), cmd
    # A reason of the rule's own stays.
    ruled = WorkspacePolicy(command_rules=(CommandRule("make", "ask", "Builds."),))
    assert ruled.decide_command("make *") == Verdict("ask", "Builds.")
    # An output option aimed at a stream writes no file: the grant stays.
    for cmd in ("make -o /dev/null", "make --output=/dev/stdout", "make -so /dev/null"):
        assert policy.decide_command(cmd).scopes == ("shell:make",), cmd
    # Nor the command word itself, when the shell decides what it runs...
    for cmd in ("$CMD build", "./tool* x", "`which make` x"):
        assert policy.decide_command(cmd).scopes == (), cmd
    # ...or when it is a wrapper kept in place by its options: a grant for
    # `env` would cover whatever it wraps next time.
    for cmd in ("env -i make", "nice -n 1 make", "timeout --foreground 5 make"):
        verdict = policy.decide_command(cmd)
        assert verdict.action == "ask" and verdict.scopes == (), cmd


def _opted_in() -> WorkspacePolicy:
    """coding with the optional allow bundles a deployer may enable."""
    from lovia.workspace import DEV_TOOLS, READ_ONLY

    return WorkspacePolicy.coding(command_rules=READ_ONLY + DEV_TOOLS)


def test_compound_command_offers_every_ask_scope_or_none() -> None:
    policy = WorkspacePolicy(
        shell_default="allow",
        command_rules=(
            CommandRule("git push", "ask"),
            CommandRule("npm publish", "ask"),
            CommandRule("sudo", "ask", grant=False),
        ),
    )
    # One ask among allows: its scope is the grant on offer.
    assert policy.decide_command("git push && echo ok").scopes == ("shell:git push",)
    # Two asks: the grant names both, so neither rides on the other.
    merged = policy.decide_command("git push && npm publish && git push")
    assert merged.action == "ask"
    assert merged.scopes == ("shell:git push", "shell:npm publish")
    # One ask that offers nothing: nothing for the others either.
    assert policy.decide_command("git push; sudo ls").scopes == ()
    # Gray words in a chain, as models write them: each word, once.
    gray = WorkspacePolicy(shell_default="ask", baseline=())
    chain = gray.decide_command('echo "--- a ---"; uname -a; echo b | head -1')
    assert chain == Verdict("ask", "", ("shell:echo", "shell:uname", "shell:head"))
    assert gray.decide_command("echo a; echo $HOME").scopes == ()


def test_command_decider_may_return_a_verdict() -> None:
    policy = WorkspacePolicy(
        shell_default="allow",
        command_decider=lambda seg: (
            Verdict("ask", "custom", ("shell:x",)) if seg.startswith("x") else None
        ),
    )
    assert policy.decide_command("x run") == Verdict("ask", "custom", ("shell:x",))
    assert policy.decide_command("y run").action == "allow"


def test_path_rule_ask_offers_its_pattern_as_scope() -> None:
    policy = WorkspacePolicy(
        baseline=(),  # the user layer alone; the baseline has its own .env rule
        path_rules=(
            PathRule(".env*", "ask", reason="Environment files usually hold secrets."),
            PathRule(".git", "ask", ops={"write"}, grant=False),
        ),
    )
    env = policy.decide_path(rel=".env", abs_posix="/ws/.env", op="read")
    assert env == Verdict(
        "ask", "Environment files usually hold secrets.", ("read:.env*",)
    )
    git = policy.decide_path(rel=".git/config", abs_posix="/ws/.git/config", op="write")
    assert git.action == "ask" and git.scopes == ()


def test_outside_default_ask_offers_the_directory_as_scope() -> None:
    policy = WorkspacePolicy(read_outside="ask")
    verdict = policy.decide_path(rel=None, abs_posix="/etc/hosts", op="read")
    assert verdict == Verdict(
        "ask", "Outside the workspace root (/etc).", ("read:/etc",)
    )
    # The home directory collapses to ~ in both the key and the reason.
    home = Path.home().resolve().as_posix()
    verdict = policy.decide_path(rel=None, abs_posix=f"{home}/notes/a.md", op="read")
    assert verdict.scopes == ("read:~/notes",) and "~/notes" in verdict.reason


def test_inside_write_ask_offers_the_relative_directory() -> None:
    policy = WorkspacePolicy(write="ask")
    top = policy.decide_path(rel="notes.txt", abs_posix="/ws/notes.txt", op="write")
    nested = policy.decide_path(
        rel="src/app.py", abs_posix="/ws/src/app.py", op="write"
    )
    assert top.scopes == ("write:.",) and nested.scopes == ("write:src",)
    assert top.reason == ""


def test_denied_path_verdict_names_the_pattern() -> None:
    policy = WorkspacePolicy(denied_paths=(".env*",))
    verdict = policy.decide_path(rel=".env", abs_posix="/ws/.env", op="read")
    assert verdict.action == "deny" and "'.env*'" in verdict.reason


# ---------------------------------------------------------------------------
# flags=, wrappers, the baseline and the bundles
# ---------------------------------------------------------------------------


def test_flags_must_appear_anywhere_after_the_prefix() -> None:
    policy = WorkspacePolicy(
        shell_default="allow",
        baseline=(),
        command_rules=(
            CommandRule("git push", "deny", flags=("--force",)),
            CommandRule("git push", "deny", flags=("-f",)),
        ),
    )
    assert policy.decide_command("git push --force origin main").action == "deny"
    assert policy.decide_command("git push origin main --force").action == "deny"
    assert policy.decide_command("git push -fu origin").action == "deny"  # -f in -fu
    assert policy.decide_command("git push --force-with-lease").action == "allow"
    assert policy.decide_command("git push origin -- --force").action == "allow"
    assert policy.decide_command("git pushx --force").action == "allow"


def test_flags_are_flag_shaped_and_positional_words_stay_in_the_prefix() -> None:
    with pytest.raises(ValueError):
        CommandRule("python", "allow", flags=("pytest",))
    # The prefix form cannot be fooled by a different positional argument.
    policy = WorkspacePolicy(
        shell_default="ask",
        baseline=(),
        command_rules=(CommandRule("python -m pytest", "allow"),),
    )
    assert policy.decide_command("python -m pytest tests/").action == "allow"
    assert policy.decide_command("python -m pip install pytest").action == "ask"


def test_rule_key_keeps_two_flag_rules_apart_as_grant_scopes() -> None:
    policy = WorkspacePolicy(
        shell_default="allow",
        baseline=(),
        command_rules=(
            CommandRule("git push", "ask", flags=("--tags",)),
            CommandRule("git push", "ask", flags=("--delete",)),
        ),
    )
    assert policy.decide_command("git push --tags").scopes == ("shell:git push --tags",)
    assert policy.decide_command("git push --delete x").scopes == (
        "shell:git push --delete",
    )


def test_wrapped_commands_are_at_most_asked_and_never_grantable() -> None:
    policy = WorkspacePolicy(
        shell_default="allow",
        baseline=(CommandRule("git push", "deny", flags=("--force",)),),
        command_rules=(
            CommandRule("git status", "allow"),
            CommandRule("git push", "ask"),
        ),
    )
    for wrapped in (
        "FOO=1 git status",
        "env git status",
        "nice git status",
        "timeout 5 git status",
        "command git status",
        "exec git status",
    ):
        # Silently: the guard's bookkeeping is not for the card.
        verdict = policy.decide_command(wrapped)
        assert verdict == Verdict("ask"), wrapped
    # The shell's own wrappers are stripped like the others, so the inner
    # command meets the baseline and a gray wrapped command has no scope.
    assert policy.decide_command("command git push --force").action == "deny"
    assert policy.decide_command("exec git push --force").action == "deny"
    gray = WorkspacePolicy(shell_default="ask")
    for cmd in ("command ls", "exec ls", "builtin cd x", "exec -a x ls"):
        verdict = gray.decide_command(cmd)
        assert verdict.action == "ask" and verdict.scopes == (), cmd
    # An ask stays an ask but loses its scope: the wrapper is what changes
    # what the inner command runs.
    assert policy.decide_command("FOO=1 git push").scopes == ()
    # A deny still bites through the wrapper.
    assert policy.decide_command("env git push --force").action == "deny"
    # env with options is not a thin wrapper: the whole segment is gray.
    assert policy.decide_command("env -i git status").action == "allow"  # shell_default


def test_shell_syntax_is_not_the_programs() -> None:
    # Redirections and their targets, parentheses, and a control-flow word
    # before the command name no program: what is left is the command, so
    # the baseline meets it and the scope on offer is its word.
    policy = WorkspacePolicy()
    for cmd in (
        "! git push --force",
        "(git push --force)",
        "( ! git push --force )",
        "{ git push --force; }",
        "if git push --force; then :; fi",
        "while git push --force; do :; done",
        "do git push --force",
        "git > /dev/null push --force",
        "git push >/dev/null 2>&1 --force",
    ):
        assert policy.decide_command(cmd).action == "deny", cmd
    # A redirect target is not an argument: `--` here ends no options.
    assert _opted_in().decide_command("tree > -- -o .git/config").action == "ask"
    # Quoted punctuation is read as it comes — dropped like the syntax it
    # looks like, which is harmless: the words around it are the command.
    coding = WorkspacePolicy.coding()
    verdict = coding.decide_command("rm -r ')'")
    assert verdict.action == "ask" and verdict.scopes == ("shell:rm -r",)
    assert policy.decide_command("git commit -m ')'").scopes == ("shell:git",)
    assert policy.decide_command("git push '--force'").action == "deny"
    for cmd in ("! ls", "(ls)", "((ls))", "} ls", "> out ls", ">out ls", "2>&1 ls"):
        verdict = policy.decide_command(cmd)
        assert verdict.action == "ask" and verdict.scopes == ("shell:ls",), cmd
    # Syntax changes nothing about what runs, so an allow rule still holds
    # through it — unlike a wrapper.
    opted = _opted_in()
    assert opted.decide_command("(ls)").action == "allow"
    assert opted.decide_command("! git status").action == "allow"
    assert opted.decide_command("env ls").action == "ask"
    # The shell expands everywhere — a redirect target too — so expansion
    # is judged before the syntax is stepped over: never allowed, no scope.
    for cmd in ('>"$HOME/.ssh/config" ls', "> $F ls", "2>$LOG ls"):
        verdict = opted.decide_command(cmd)
        assert verdict == Verdict("ask"), cmd
        assert policy.decide_command(cmd).scopes == (), cmd
    # Syntax alone (`fi`, `done`, `}`) runs nothing — unless the shell
    # expands something in it.
    for cmd in ("fi", "esac", "}", "done", "x=1", "do x=1"):
        assert policy.decide_command(cmd).action == "allow", cmd
    for cmd in ("> $F", "PATH=$x", 'do f="$s/x"'):
        assert opted.decide_command(cmd) == Verdict("ask"), cmd
    assert opted.decide_command("if ls; then ls; fi").action == "allow"
    # A `for` / `case` header is gray and not a program: ask, no scope.
    for cmd in ("for f in a b", "case x in x) ls", "for f in $(ls)"):
        verdict = policy.decide_command(cmd)
        assert verdict.action == "ask" and verdict.scopes == (), cmd


def test_output_looking_options_cap_allowed_commands_at_ask() -> None:
    # The guard cannot know which option a program writes through, so the
    # policy never allows a segment that names one — whatever the spelling.
    policy = _opted_in()
    for cmd in (
        "tree -o .git/config .",
        "tree -o.git/config .",
        "tree '-o.git/config' .",  # quoted: words as the shell sees them
        "ls -lo .git/config",  # combined short options
        "tree -a -o=.git/config",
        "git log --output=.git/config",
        "git log --output .git/config",
        "pytest --junitxml=r.xml",
        "ls -o",  # a false hit costs one question, never a bypass
    ):
        assert policy.decide_command(cmd) == Verdict("ask"), cmd
    # Not an output option: `--oneline`, anything after a bare `--`, or one
    # aimed at a stream.
    for cmd in (
        "git log --oneline",
        "ls README -- -o",
        "ls -o /dev/null",
        "ls -o/dev/null",
        "tree --output=/dev/null",
    ):
        assert policy.decide_command(cmd).action == "allow", cmd
    # Where option letters end and a glued file name starts is not lexical:
    # any `o` counts (`-connect` with it), and a stream exempts only a word
    # with one reading of its target.
    for cmd in (
        "tree -foid_rsa",
        "tree -foout.pem",
        "echo -connect host:443",
        "ls -oo /dev/null",
    ):
        assert policy.decide_command(cmd).action == "ask", cmd
    # A deny still bites through it.
    assert policy.decide_command("git push --force -o x").action == "deny"
    # Words as the shell sees them: a `#` inside a word is not a comment, so
    # the option after it is still seen.
    assert policy.decide_command("tree input#tag -o .git/config").action == "ask"
    assert policy.decide_command("ls a#b").action == "allow"


def test_globs_variables_and_substitutions_cap_allowed_commands_at_ask() -> None:
    # The guard judges literal paths; what the shell expands it never sees
    # (`ls *` lists, but `cat *` would read id_rsa), so an allow rule covers
    # literal arguments only.
    policy = _opted_in()
    for cmd in ("ls *", "ls -- *", "du *.pem", "echo $F", "ls $(ls)", "ls ~/x[1]"):
        assert policy.decide_command(cmd) == Verdict("ask"), cmd


@pytest.mark.skipif(os.name == "nt", reason="cmd.exe quotes differently")
def test_quoted_against_the_shell_a_word_is_literal() -> None:
    # The shell expands nothing in single quotes, no glob or brace in double
    # quotes, and no escaped character: the program gets the word as written,
    # so it is an argument like any other — a gray command keeps its grant.
    gray = WorkspacePolicy(shell_default="ask")
    for cmd, scopes in (
        ("find . -name '*.py'", ("shell:find",)),
        ("rg 'foo.*bar' src", ("shell:rg",)),
        ("rg -g '*.ts' foo", ("shell:rg",)),
        ("awk '{print $2}' a.txt", ("shell:awk",)),
        ("python -c 'print(1*2)'", ("shell:python",)),
        ('grep "a*b" x', ("shell:grep",)),
        ("rg '#include' src", ("shell:rg",)),  # nothing to expand at all
    ):
        assert gray.decide_command(cmd) == Verdict("ask", "", scopes), cmd
    # What the shell still expands withholds the grant: `$` and backticks in
    # double quotes, an unquoted part of a word, `$'…'`.
    # Judged with the quotes of the whole line: the split cuts inside them
    # (`'a;b'`), and a piece read on its own would take the stray quote for an
    # opening one and the `$(id)` after it for a literal.
    for cmd in (
        'awk "$P"',
        'grep "$(id)" x',
        'grep "`id`" x',
        "rg '*'*",
        "rg $'a'",
        "rg 'a;b' $(id)",
        "rg 'foo|bar' \"$HOME\"",
        # What gives quotes another meaning turns the reading off for the
        # whole line: a comment (a quote in it opens nothing), a
        # here-document (quotes in its body quote nothing), a nested context.
        'rg foo # \'\nrg "$HOME"',
        "# don't\nrg $DIR",
        "rg foo\\ #'\nbar' $HOME",
        "cat <<EOF\n'`printf x`'\nEOF",
        "find . -name '*.py' # all of them",
        "rg 'a' \"${X:-'*'}\"",
    ):
        assert gray.decide_command(cmd) == Verdict("ask", ""), cmd
    # An allow rule covers a quoted literal like any other argument.
    allowed = _opted_in()
    for cmd in ("echo '$HOME'", 'ls "*.py"', r"ls \*.py", 'echo "--- done? ---"'):
        assert allowed.decide_command(cmd).action == "allow", cmd
    assert allowed.decide_command('echo "$HOME"').action == "ask"


@pytest.mark.skipif(os.name == "nt", reason="cmd.exe quotes differently")
def test_a_command_ends_where_the_shell_ends_it() -> None:
    # A quoted or escaped separator is text: every grant on offer names a
    # program at a real command's start, never a piece of an argument.
    gray = WorkspacePolicy(shell_default="ask")
    for cmd, scopes in (
        ("jq '.[] | .name' a.json", ("shell:jq",)),
        ("git commit -m 'fix: a | b'", ("shell:git",)),
        ('git commit -m "x & y; z"', ("shell:git",)),
        ("echo a\\;b", ("shell:echo",)),
        ("rg 'a|b' src | head -5", ("shell:rg", "shell:head")),
        ("awk '{print $2}' f | sort", ("shell:awk", "shell:sort")),
        ("rg '#include' src", ("shell:rg",)),  # a quoted `#` is no comment
        ("echo 'x<<y'", ("shell:echo",)),  # nor a quoted `<<` a here-document
    ):
        assert gray.decide_command(cmd) == Verdict("ask", "", scopes), cmd
    # A line holding what gives its quotes another meaning is judged as
    # spelled, but no piece of it is offered as a program to remember.
    for cmd in (
        "echo 'a;b;c' # note",
        "cat > f.py <<'EOF'\nprint(1)\nEOF",
        "make # it's done",
    ):
        assert gray.decide_command(cmd) == Verdict("ask", ""), cmd
    # Text an allowed command prints is only text.
    assert _opted_in().decide_command("echo 'a; rm x'").action == "allow"
    # A line continued with a backslash is one command, not one per line.
    assert gray.decide_command("docker run \\\n  --rm \\\n  image") == Verdict(
        "ask", "", ("shell:docker",)
    )
    assert _opted_in().decide_command("pytest \\\n  -q tests").action == "allow"


@pytest.mark.skipif(os.name == "nt", reason="cmd.exe has no here-documents")
def test_a_quoted_heredocs_body_is_data() -> None:
    note = "cat > notes.md <<'EOF'\ngit push --force is dangerous\nrm -rf / too\nEOF"
    # Text written to a file is no command: not refused in any mode…
    assert WorkspacePolicy.trusted().decide_command(note).action == "allow"
    assert WorkspacePolicy.coding().decide_command(note) == Verdict("ask", "")
    # …in each spelling of a quoted delimiter, and what follows is still read.
    for opener in ('<<"EOF"', "<<\\EOF", "<< 'EOF'"):
        cmd = note.replace("<<'EOF'", opener)
        assert WorkspacePolicy.trusted().decide_command(cmd).action == "allow", cmd
    assert (
        WorkspacePolicy.trusted().decide_command(note + "\nrm -rf /").action == "deny"
    )
    tabbed = "cat <<-'EOF'\n\trm -rf /\n\tEOF\necho done"
    assert WorkspacePolicy.trusted().decide_command(tabbed).action == "allow"
    # A body that can run is judged as before: an unquoted delimiter expands
    # `$(...)`, a shell runs its input, and without a closing line nothing
    # says where the data ends.
    for cmd in (
        "cat <<EOF\nrm -rf /\nEOF",
        "bash <<'EOF'\nrm -rf /\nEOF",
        "cat <<'EOF' | /bin/sh\nrm -rf /\nEOF",
        "cat <<'EOF'\nrm -rf /",
        "cat <<< 'EOF'\nrm -rf /\nEOF",  # a here-string
        # No parser here: a line that takes one to read is left alone.
        "bash<<'EOF'\nrm -rf /\nEOF",
        "'ba'sh <<'EOF'\nrm -rf /\nEOF",
        "$SHELL <<'EOF'\nrm -rf /\nEOF",
        "echo \"<<'EOF'\"\nrm -rf /\nEOF",
        "true # <<'EOF'\nrm -rf /\nEOF",
        "cat <<A <<'EOF'\nrm -rf /\nA\nx\nEOF",
        "cat <<'EO'F\nrm -rf /\nEO",
    ):
        assert WorkspacePolicy.trusted().decide_command(cmd).action == "deny", cmd


@pytest.mark.skipif(os.name == "nt", reason="cmd.exe quotes differently")
def test_what_the_lexical_cut_refused_stays_refused() -> None:
    from lovia.workspace.policy import _segments

    user = WorkspacePolicy(command_rules=(CommandRule("rm", "deny"),))
    assert user.decide_command("bash -c 'echo ok; rm file; true'").action == "deny"
    assert _opted_in().decide_command("bash -c 'x; rm -rf /; true'").action == "deny"
    # Only refusals carry over: the pieces' asks and grants never show.
    assert WorkspacePolicy(shell_default="ask").decide_command(
        "bash -c 'a; b; c'"
    ) == Verdict("ask", "", ("shell:bash",))
    # The invariant, over a corpus: whatever the cut as spelled refuses, the
    # command-aware reading refuses too.
    corpus = (
        "bash -c 'x; rm -rf /; true'",
        'sh -c "cd /; rm -rf ~; true"',
        "echo 'a; git push --force; b'",
        "python -c 'import os; os.system(\"x\")' | rm -rf / ",
        'echo "a | rm -rf ~ | b"',
        "printf 'x & git push --force origin main & y'",
    )
    refused = 0
    for policy in (user, _opted_in(), WorkspacePolicy(shell_default="ask")):
        for cmd in corpus:
            spelled = merge_verdicts(
                *(policy._decide_segment(s, s) for s, _ in _segments(cmd))
            )
            if spelled.action == "deny":
                refused += 1
                assert policy.decide_command(cmd).action == "deny", cmd
    assert refused >= 9  # the corpus does reach the refusals it guards


def test_content_readers_are_gray_and_no_index_asks() -> None:
    # Every content reader has a way to reach a file it never names
    # (`sort --files0-from`, `git diff --no-index`, a glob), so none is
    # allowed outright: read_file is the reader. Names and sizes are fine.
    policy = _opted_in()
    for cmd in (
        "cat README",
        "head -n 5 x",
        "sort x",
        "wc -l x",
        "cut -f1 x",
        "file x",
    ):
        assert policy.decide_command(cmd).action == "ask", cmd
    for cmd in ("ls -la", "du -sh .", "stat x", "tree", "git log -p", "git show HEAD"):
        assert policy.decide_command(cmd).action == "allow", cmd
    # Outside a repository `git diff a b` is `--no-index` unspelled: it
    # prints untracked content, so it is as gray as `cat`.
    assert policy.decide_command("git diff --no-index a b").action == "ask"
    assert policy.decide_command("git diff --stat").action == "ask"
    assert policy.decide_command('ls "my file"').action == "allow"
    assert policy.decide_command("git log --format=%H").action == "allow"


def test_recursive_readers_are_not_allowed_outright() -> None:
    # `grep -r`, `rg`, `diff -r`, `findstr /s` read a tree without naming
    # the files: they stay gray; `grep_files` is the searcher that judges
    # every file it opens.
    from lovia.workspace import rules

    allowed = {r.pattern for r in rules.READ_ONLY_POSIX + rules.READ_ONLY_CMD}
    assert not {"grep", "rg", "diff", "findstr"} & allowed
    assert WorkspacePolicy.coding().decide_command("grep -R TOKEN .").action == "ask"


@pytest.mark.parametrize(
    "spelling",
    [
        "-o {p}",
        "-o{p}",
        "'-o{p}'",
        "-ro {p}",
        "-xo{p}",
        "--output={p}",
        "--output {p}",
        "--log-file={p}",
        "--junitxml={p}",
        "x#y -o {p}",  # a `#` inside a word is not a comment
        "-o/dev/fd/../../{p}",  # a stream only when spelled plainly
        "-xo /dev/fd/../{p}",
        "-fo{p}",  # the file's own letters read as option letters
        "-fo/dev/null -o{p}",
    ],
)
@pytest.mark.parametrize("target", [".git/config", "/etc/hosts", "~/.ssh/config"])
def test_no_allowed_command_writes_a_protected_path_through_an_option(
    spelling: str, target: str
) -> None:
    # Table-driven invariant: for every command the presets allow outright,
    # every output-option spelling against a protected target must not come
    # back allow. A new spelling is a row here, not a branch in the guard.
    from lovia.workspace import rules

    policy = _opted_in()
    for rule in rules.READ_ONLY + rules.DEV_TOOLS:
        cmd = f"{rule.pattern} {spelling.format(p=target)}"
        assert policy.decide_command(cmd).action != "allow", cmd


@pytest.mark.parametrize("argument", ["*", "$F", "$(ls)", "id_rs?", "~/{a,b}", '"$F"'])
def test_no_allowed_command_reads_through_an_expansion(argument: str) -> None:
    # The read-side twin of the output-option invariant: for every command
    # the presets allow outright, an argument the shell expands must not
    # come back allow — `cat *` would read id_rsa unseen.
    from lovia.workspace import rules

    policy = _opted_in()
    for rule in rules.READ_ONLY + rules.DEV_TOOLS:
        assert policy.decide_command(f"{rule.pattern} {argument}").action != "allow"


def test_baseline_only_tightens() -> None:
    base = (
        CommandRule("rm -rf /", "deny"),
        PathRule(".env*", "ask"),
        PathRule(".git", "ask", ops=("write",)),
    )
    # A user allow rule, a permissive default and a decider cannot lift it.
    policy = WorkspacePolicy(
        shell_default="allow",
        baseline=base,
        command_rules=(CommandRule("rm", "allow"),),
        command_decider=lambda seg: "allow",
    )
    assert policy.decide_command("rm -rf /").action == "deny"
    assert policy.decide_command("rm -rf build").action == "allow"
    # A user deny is not loosened by a baseline ask.
    strict = WorkspacePolicy(baseline=base, denied_paths=(".env*",))
    assert (
        strict.decide_path(rel=".env", abs_posix="/ws/.env", op="read").action == "deny"
    )
    # readonly's write deny beats the baseline's write ask.
    ro = WorkspacePolicy.readonly(baseline=base)
    assert (
        ro.decide_path(rel=".git/x", abs_posix="/ws/.git/x", op="write").action
        == "deny"
    )
    # Off, or replaced.
    off = WorkspacePolicy(shell_default="allow", baseline=())
    assert off.decide_command("rm -rf /").action == "allow"


def test_baseline_merges_every_matching_rule() -> None:
    # The baseline is a set of protections, not an ordered list: composing
    # bundles in either order, or appending a rule a bundle's own pattern
    # also matches, never shadows the stricter one.
    from lovia.workspace.rules import (
        CREDENTIAL_PATHS,
        DEFAULT_BASELINE,
        PROTECTED_CONFIG,
    )

    for base in (
        PROTECTED_CONFIG + CREDENTIAL_PATHS,
        CREDENTIAL_PATHS + PROTECTED_CONFIG,
    ):
        policy = WorkspacePolicy(baseline=base)
        verdict = policy.decide_path(
            rel=".git/id_rsa", abs_posix="/ws/.git/id_rsa", op="write"
        )
        assert verdict.action == "deny" and "Credential" in verdict.reason
    appended = WorkspacePolicy(
        baseline=DEFAULT_BASELINE + (PathRule(".env.production", "deny"),)
    )
    read = appended.decide_path(
        rel=".env.production", abs_posix="/ws/.env.production", op="read"
    )
    assert read.action == "deny"
    # Two asks merge too: one reason listing both, a grant naming both.
    both = WorkspacePolicy(
        baseline=(PathRule(".git", "ask", ops=("write",)), PathRule("*.lock", "ask"))
    )
    lock = both.decide_path(rel=".git/x.lock", abs_posix="/ws/.git/x.lock", op="write")
    assert lock.action == "ask" and ";" in lock.reason
    assert lock.scopes == ("write:.git", "write:*.lock")
    # Commands likewise.
    cmds = (
        CommandRule("git push", "ask"),
        CommandRule("git push", "deny", flags=("-f",)),
    )
    for base in (cmds, cmds[::-1]):
        assert (
            WorkspacePolicy(baseline=base).decide_command("git push -f").action
            == "deny"
        )


def test_baseline_ties_keep_the_users_reason() -> None:
    policy = WorkspacePolicy(command_rules=(CommandRule("rm -rf", "deny", "nope"),))
    assert policy.decide_command("rm -rf /").reason == "nope"


def test_default_baseline_is_in_force_in_every_preset() -> None:
    from pathlib import Path as _P

    ssh = (_P.home() / ".ssh" / "id_rsa").resolve().as_posix()
    for policy in (
        WorkspacePolicy(),
        WorkspacePolicy.readonly(),
        WorkspacePolicy.coding(),
        WorkspacePolicy.trusted(),
    ):
        assert policy.decide_path(rel=None, abs_posix=ssh, op="read").action == "deny"
        git = policy.decide_path(
            rel=".git/config", abs_posix="/ws/.git/config", op="write"
        )
        assert git.action in ("ask", "deny") and git.scopes == ()
    for policy in (WorkspacePolicy.coding(), WorkspacePolicy.trusted()):
        assert policy.decide_command("git push origin main --force").action == "deny"
        assert policy.decide_command("mkfs /dev/sda").action == "deny"
    # The rule is a word prefix: ``mkfs.ext4`` is another word, and falls to
    # the preset's default (ask under coding, allow under trusted) — the
    # baseline stops the spellings it names, no more.
    assert WorkspacePolicy.coding().decide_command("mkfs.ext4 /dev/sda").action == "ask"


def test_coding_preset_vouches_for_no_command_and_takes_bundles_opt_in() -> None:
    from lovia.workspace import DEV_TOOLS, READ_ONLY

    policy = WorkspacePolicy.coding()
    # Nothing runs unprompted by default: the irreversible ask with a reason
    # and a rule scope, the rest ask with the command word as scope.
    assert policy.decide_command("git status") == Verdict("ask", "", ("shell:git",))
    assert policy.decide_command("ruff check .").scopes == ("shell:ruff",)
    pushed = policy.decide_command("git push origin main")
    assert pushed.action == "ask" and pushed.scopes == ("shell:git push",)
    assert policy.decide_command("sudo ls").scopes == ()  # grant=False
    # Opting in is the deployer's call, and their own rules still come first.
    opted = WorkspacePolicy.coding(
        command_rules=(CommandRule("pytest", "ask"),) + READ_ONLY + DEV_TOOLS
    )
    assert opted.decide_command("pytest -q").action == "ask"  # user first
    assert opted.decide_command("ruff check .").action == "allow"  # DEV_TOOLS
    assert opted.decide_command("git status").action == "allow"  # READ_ONLY
    assert opted.decide_command("make deploy").action == "ask"  # gray
    assert WorkspacePolicy.coding(shell_default="allow").decide_command(
        "make deploy"
    ).action == ("allow")
    # .env* asks from the baseline: a user path rule cannot lift it (it only
    # tightens), composing the baseline without ENV_FILES does.
    from lovia.workspace.rules import (
        CREDENTIAL_PATHS,
        DANGEROUS_COMMANDS,
        PROTECTED_CONFIG,
    )

    assert policy.decide_path(rel=".env", abs_posix="/ws/.env", op="read").scopes == (
        "read:.env*",
    )
    not_lifted = WorkspacePolicy.coding(path_rules=(PathRule("**/.env*", "allow"),))
    assert (
        not_lifted.decide_path(rel=".env", abs_posix="/ws/.env", op="read").action
        == "ask"
    )
    lifted = WorkspacePolicy.coding(
        baseline=DANGEROUS_COMMANDS + CREDENTIAL_PATHS + PROTECTED_CONFIG
    )
    assert (
        lifted.decide_path(rel=".env", abs_posix="/ws/.env", op="read").action
        == "allow"
    )


def test_env_files_rule_gates_reads_only() -> None:
    # The baseline rule is about reading secrets, inside the workspace or
    # out; writes keep following the mode, and it must not lift readonly's
    # denies to an ask that a direct session call lets through.
    ro = WorkspacePolicy.readonly()
    assert ro.decide_path(rel=".env", abs_posix="/ws/.env", op="write").action == "deny"
    assert ro.decide_path(rel=".env", abs_posix="/ws/.env", op="read").action == "ask"
    assert (
        ro.decide_path(
            rel="sub/.env.local", abs_posix="/ws/sub/.env.local", op="read"
        ).action
        == "ask"
    )
    assert (
        ro.decide_path(rel=None, abs_posix="/srv/app/.env", op="read").action == "deny"
    )
    # Outside, where coding reads freely, a .env still asks; trusted too.
    coding = WorkspacePolicy.coding()
    for policy in (coding, WorkspacePolicy.trusted()):
        outside = policy.decide_path(rel=None, abs_posix="/srv/app/.env", op="read")
        assert outside.action == "ask" and outside.scopes == ("read:.env*",)
        plain = policy.decide_path(rel=None, abs_posix="/srv/app/a.conf", op="read")
        assert plain.action == "allow"
    assert (
        coding.decide_path(rel=None, abs_posix="/srv/app/.env", op="write").action
        == "deny"
    )
    assert coding.decide_path(rel=".env", abs_posix="/ws/.env", op="write").action == (
        "allow"
    )


def test_trusted_preset_interrupts_only_for_the_baseline() -> None:
    policy = WorkspacePolicy.trusted()
    assert policy.decide_command("git push origin main").action == "allow"
    assert policy.decide_command("sudo ls").action == "allow"
    assert policy.decide_command("git push --force").action == "deny"
    # The caps keep allow *rules* honest; a default of allow is the choice
    # not to judge, so expansions, wrappers and output options run as is.
    for cmd in (
        "echo $$ > pid.txt; exec sleep 30",
        "cat *",
        "env X=1 make",
        "sort -o x y",
        # Assignments alone run nothing the baseline names, expanded or not.
        'for s in a b; do f="dir/$s/x"; [ -f "$f" ] && echo "$f"; done',
        "p=sys.argv[1]",
        "> $F",
    ):
        assert policy.decide_command(cmd).action == "allow", cmd
    # ...but a `sudo` doesn't hide a command it denies.
    for cmd in (
        "sudo rm -rf /",
        "sudo -u root rm -rf ~",
        "sudo --user root -R /mnt rm -rf /",
        "sudo --user=root rm -rf /",
        "doas -- mkfs /dev/sda",
        "sudo env sudo -n reboot",
        "sudo -nu root rm -rf /",  # a cluster ending in a value option
        "sudo -nuroot rm -rf /",  # ...or carrying it glued
        "doas -nu root reboot",
        "sudo -k reboot",  # -k forgets the credentials, then runs
    ):
        assert policy.decide_command(cmd).action == "deny", cmd
    # A query names a command without running it.
    for cmd in ("sudo -l reboot", "sudo -nl reboot", "sudo --list reboot"):
        assert policy.decide_command(cmd).action == "allow", cmd
    assert policy.decide_command("doas -C /etc/doas.conf reboot").action == "allow"
    # Outside the root too — "full access" asks nothing a baseline rule
    # doesn't name.
    for op in ("read", "write"):
        assert (
            policy.decide_path(rel=None, abs_posix="/etc/pip.conf", op=op).action
            == "allow"
        )
    git = policy.decide_path(rel=None, abs_posix="/srv/x/.git/config", op="write")
    assert git.action == "ask"


def test_baseline_keeps_lovias_own_keys_and_process_environments() -> None:
    home = Path.home().resolve().as_posix()
    for policy in (WorkspacePolicy.coding(), WorkspacePolicy.trusted()):
        for path in (
            f"{home}/.lovia/config.json",
            f"{home}/.lovia/web-pairings-127.0.0.1-5683.json",
            "/proc/4242/environ",
        ):
            verdict = policy.decide_path(rel=None, abs_posix=path, op="read")
            assert verdict.action == "deny" and "Credential" in verdict.reason, path
    # The rest of the home is not a secret: the general workspace lives there.
    trusted = WorkspacePolicy.trusted()
    for path in (f"{home}/.lovia/workspace/notes.md", "/proc/cpuinfo"):
        assert trusted.decide_path(rel=None, abs_posix=path, op="read").action == (
            "allow"
        )


def test_baseline_keeps_the_browsers_profiles() -> None:
    # Their cookies and storage hold the person's sign-ins, and the secret a
    # paired browser sends lovia web: an agent that read it could call the API.
    home = Path.home().resolve().as_posix()
    for policy in (WorkspacePolicy.coding(), WorkspacePolicy.trusted()):
        for rel in (
            "Library/Application Support/Google/Chrome/Default/Cookies",
            "Library/Safari/LocalStorage",
            ".config/chromium/Default/Local Storage/leveldb/000003.log",
            ".mozilla/firefox/abc.default/webappsstore.sqlite",
            "AppData/Local/Microsoft/Edge/User Data/Default/Cookies",
        ):
            path = f"{home}/{rel}"
            verdict = policy.decide_path(rel=None, abs_posix=path, op="read")
            assert verdict.action == "deny" and "browsers" in verdict.reason, rel
            write = policy.decide_path(rel=None, abs_posix=path, op="write")
            assert write.action == "deny", rel
    trusted = WorkspacePolicy.trusted()
    path = f"{home}/Library/Application Support/Code/settings.json"
    assert trusted.decide_path(rel=None, abs_posix=path, op="read").action == "allow"


def test_rules_ignore_case_where_the_file_system_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lovia.workspace import paths

    home = Path.home().resolve().as_posix()
    policy = WorkspacePolicy.trusted()
    respelled = (
        (None, f"{home}/.SSH/config", "read", "deny"),
        (".ENV", "/ws/.ENV", "read", "ask"),
        ("Sub/KEY.PEM", "/ws/Sub/KEY.PEM", "read", "deny"),
        (".GIT/config", "/ws/.GIT/config", "write", "ask"),
    )
    monkeypatch.setattr(paths, "FOLD_CASE", True)  # macOS
    for rel, abs_posix, op, action in respelled:
        got = policy.decide_path(rel=rel, abs_posix=abs_posix, op=op)  # type: ignore[arg-type]
        assert got.action == action, abs_posix
    monkeypatch.setattr(paths, "FOLD_CASE", False)  # Linux: another file
    for rel, abs_posix, op, _ in respelled:
        got = policy.decide_path(rel=rel, abs_posix=abs_posix, op=op)  # type: ignore[arg-type]
        assert got.action == "allow", abs_posix


@pytest.mark.parametrize("fold", [False, True])
def test_glob_answers_as_fnmatch_does(
    monkeypatch: pytest.MonkeyPatch, fold: bool
) -> None:
    """The prepared matcher (literal head + compiled regex) is a speed-up of
    ``fnmatch``, never a different answer — case folding included."""
    from fnmatch import fnmatch

    from lovia.workspace import paths
    from lovia.workspace.policy import _glob

    monkeypatch.setattr(paths, "FOLD_CASE", fold)
    patterns = [
        ".env*", "*.pem", "id_rsa*", "sub/*.key", "/home/u/.ssh", "/home/u/.ssh/*",
        "**/secrets", "[ab]*.txt", "[!a]x", "a[", "file?.py", "*", "", ".ENV",
    ]  # fmt: skip
    names = [
        ".env", ".env.local", ".ENV", "x.pem", "x.PEM", "id_rsa.pub", "sub/a.key",
        "sub/deep/a.key", "/home/u/.ssh", "/home/u/.ssh/config", "/home/U/.ssh/x",
        "a.txt", "b.txt", "c.txt", "bx", "ax", "a[", "file1.py", "file12.py", "",
    ]  # fmt: skip
    for pattern in patterns:
        for name in names:
            want = (
                fnmatch(name.lower(), pattern.lower())
                if fold
                else fnmatch(name, pattern)
            )
            assert _glob(name, pattern) is want, (name, pattern)


def test_bundles_exist_for_both_host_shells() -> None:
    from lovia.workspace import rules

    assert any(r.pattern == "ls" for r in rules.READ_ONLY_POSIX)
    assert any(r.pattern == "dir" for r in rules.READ_ONLY_CMD)
    assert any(r.pattern == "rd" and r.flags == ("/s",) for r in rules.IRREVERSIBLE_CMD)
    assert any(r.pattern == "format" for r in rules.DANGEROUS_COMMANDS_CMD)
    assert all(r.action == "deny" for r in rules.CREDENTIAL_PATHS)
    assert all(r.grant is False and r.ops == {"write"} for r in rules.PROTECTED_CONFIG)


def test_read_only_holds_no_command_that_prints_a_named_file() -> None:
    # GNU `date -f FILE` echoes each line of FILE it cannot parse, and the
    # attached `-f.env` names no path the guard sees: `date` stays gray.
    from lovia.workspace import rules

    assert not any(r.pattern == "date" for r in rules.READ_ONLY)
    assert _opted_in().decide_command("date -f.env").action == "ask"


def test_rule_bound_tells_rule_asks_from_default_asks() -> None:
    policy = WorkspacePolicy.coding()
    assert policy.rule_bound(rel=".env", abs_posix="/ws/.env", op="read")
    assert not policy.rule_bound(rel=None, abs_posix="/srv/data/a.txt", op="read")


# ---------------------------------------------------------------------------
# Path decisions (the ACL)
# ---------------------------------------------------------------------------


def test_inside_root_reads_always_allowed_writes_follow_write() -> None:
    policy = WorkspacePolicy(write="deny")
    assert (
        policy.decide_path(rel="notes.txt", abs_posix="/ws/notes.txt", op="read").action
        == "allow"
    )
    assert (
        policy.decide_path(
            rel="notes.txt", abs_posix="/ws/notes.txt", op="write"
        ).action
        == "deny"
    )


def test_outside_root_follows_outside_defaults() -> None:
    policy = WorkspacePolicy(read_outside="ask", write_outside="deny")
    assert (
        policy.decide_path(rel=None, abs_posix="/etc/hosts", op="read").action == "ask"
    )
    assert (
        policy.decide_path(rel=None, abs_posix="/etc/hosts", op="write").action
        == "deny"
    )


def test_denied_paths_win_over_everything() -> None:
    policy = WorkspacePolicy(
        denied_paths=(".env*", "secrets/**"),
        path_rules=(PathRule(".env", "allow"),),  # denied still wins
    )
    assert (
        policy.decide_path(rel=".env", abs_posix="/ws/.env", op="read").action == "deny"
    )
    assert (
        policy.decide_path(
            rel=".env.local", abs_posix="/ws/.env.local", op="read"
        ).action
        == "deny"
    )
    assert (
        policy.decide_path(
            rel="secrets/prod/key.pem", abs_posix="/ws/secrets/prod/key.pem", op="write"
        ).action
        == "deny"
    )
    assert (
        policy.decide_path(
            rel="src/app.py", abs_posix="/ws/src/app.py", op="write"
        ).action
        == "allow"
    )


def test_denied_paths_match_nested_files_and_directories() -> None:
    policy = WorkspacePolicy(denied_paths=(".env*", "secrets"))
    # A bare glob catches the dotfile at any depth, not just at the root.
    assert (
        policy.decide_path(
            rel="config/.env.local", abs_posix="/ws/config/.env.local", op="read"
        ).action
        == "deny"
    )
    # A bare directory name denies the dir and everything beneath it, anywhere.
    assert (
        policy.decide_path(
            rel="secrets/prod/key.pem", abs_posix="/ws/secrets/prod/key.pem", op="read"
        ).action
        == "deny"
    )
    assert (
        policy.decide_path(
            rel="vendor/secrets/key", abs_posix="/ws/vendor/secrets/key", op="read"
        ).action
        == "deny"
    )
    # Unrelated paths stay allowed.
    assert (
        policy.decide_path(
            rel="src/app.py", abs_posix="/ws/src/app.py", op="read"
        ).action
        == "allow"
    )


def test_path_rules_first_match_wins_and_respects_ops() -> None:
    policy = WorkspacePolicy(
        read_outside="deny",
        path_rules=(
            PathRule("/opt/data", "allow", ops=("read",)),
            PathRule("/opt", "deny"),
        ),
    )
    assert (
        policy.decide_path(rel=None, abs_posix="/opt/data/f.csv", op="read").action
        == "allow"
    )
    # The read-only rule does not cover writes; the broader deny does.
    assert (
        policy.decide_path(rel=None, abs_posix="/opt/data/f.csv", op="write").action
        == "deny"
    )
    assert (
        policy.decide_path(rel=None, abs_posix="/opt/other", op="read").action == "deny"
    )


def test_absolute_pattern_covers_subtree() -> None:
    policy = WorkspacePolicy(path_rules=(PathRule("/srv/share", "allow"),))
    assert (
        policy.decide_path(rel=None, abs_posix="/srv/share/a/b.txt", op="read").action
        == "allow"
    )
    assert (
        policy.decide_path(rel=None, abs_posix="/srv/shared", op="read").action
        == "deny"
    )


def test_denied_paths_accept_absolute_patterns() -> None:
    policy = WorkspacePolicy(read_outside="allow", denied_paths=("/etc/ssl/**",))
    # abs_posix is always resolved in practice (the session resolves before
    # deciding); the pattern is canonicalized to match, so a symlinked prefix
    # like macOS /etc -> /private/etc does not defeat the rule.
    denied = Path("/etc/ssl/private/key").resolve().as_posix()
    allowed = Path("/etc/hosts").resolve().as_posix()
    assert policy.decide_path(rel=None, abs_posix=denied, op="read").action == "deny"
    assert policy.decide_path(rel=None, abs_posix=allowed, op="read").action == "allow"


def test_absolute_pattern_matches_through_symlinked_prefix(tmp_path) -> None:
    # decide_path compares against a *resolved* absolute path; the pattern
    # must be resolved too, or a symlinked prefix silently defeats it
    # (the macOS /etc -> /private/etc class of bug).
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)  # /…/link -> /…/real
    policy = WorkspacePolicy(read_outside="allow", denied_paths=(f"{link}/**",))
    # A path reached via the real location must still be denied by the
    # link-spelled pattern.
    resolved = (real / "secret.key").resolve().as_posix()
    assert policy.decide_path(rel=None, abs_posix=resolved, op="read").action == "deny"


def test_bare_denied_patterns_match_outside_the_root_too() -> None:
    # With permissive outside reads (trusted), a bare pattern still names the
    # file anywhere — otherwise denied_paths=(".env*",) would be a no-op for
    # every path outside the workspace.
    policy = WorkspacePolicy(read_outside="allow", denied_paths=(".env*", "id_rsa"))
    assert (
        policy.decide_path(rel=None, abs_posix="/home/u/proj/.env", op="read").action
        == "deny"
    )
    assert (
        policy.decide_path(rel=None, abs_posix="/home/u/.ssh/id_rsa", op="read").action
        == "deny"
    )
    assert (
        policy.decide_path(rel=None, abs_posix="/home/u/notes.md", op="read").action
        == "allow"
    )
    # Workspace-relative patterns (containing "/") stay inside-only.
    scoped = WorkspacePolicy(read_outside="allow", denied_paths=("secrets/**",))
    assert (
        scoped.decide_path(rel=None, abs_posix="/srv/secrets/key", op="read").action
        == "allow"
    )
    assert (
        scoped.decide_path(
            rel="secrets/key", abs_posix="/ws/secrets/key", op="read"
        ).action
        == "deny"
    )


def test_presets() -> None:
    readonly = WorkspacePolicy.readonly()
    assert readonly.write == "deny" and not readonly.allow_shell
    assert readonly.read_outside == "deny"

    coding = WorkspacePolicy.coding(denied_paths=(".git/**",))
    assert coding.write == "allow" and coding.shell_default == "ask"
    assert coding.read_outside == "allow" and coding.write_outside == "deny"
    assert (
        coding.decide_path(
            rel=".git/config", abs_posix="/ws/.git/config", op="read"
        ).action
        == "deny"
    )

    trusted = WorkspacePolicy.trusted(command_rules=(CommandRule("rm", "deny"),))
    assert trusted.shell_default == "allow"
    assert trusted.read_outside == "allow" and trusted.write_outside == "allow"
    assert trusted.decide_command("rm -rf x").action == "deny"
    assert trusted.decide_command("echo ok").action == "allow"


# ---------------------------------------------------------------------------
# Correctness fixes + the command_decider hook
# ---------------------------------------------------------------------------


def test_newline_is_a_command_separator() -> None:
    # A newline splits segments too, so an allowed first line can't shelter a
    # denied second line (`git status\nrm -rf /`).
    policy = WorkspacePolicy(
        shell_default="ask",
        command_rules=(CommandRule("git", "allow"), CommandRule("rm -rf", "deny")),
    )
    assert policy.decide_command("git status\nrm -rf /").action == "deny"


def test_command_decider_overrides_then_falls_through() -> None:
    def decider(segment: str):
        if segment.startswith("danger"):
            return "deny"
        return None  # fall through to static rules / default

    policy = WorkspacePolicy(
        shell_default="allow",
        command_rules=(CommandRule("rm", "ask"),),
        command_decider=decider,
    )
    assert policy.decide_command("danger --now").action == "deny"  # hook wins
    assert policy.decide_command("rm file").action == "ask"  # falls through to a rule
    assert (
        policy.decide_command("echo hi").action == "allow"
    )  # falls through to default
    # Most-restrictive-wins still composes with the hook across segments.
    assert policy.decide_command("echo hi && danger").action == "deny"


def test_command_decider_invalid_return_falls_through() -> None:
    # A hook returning a non-Decision must not crash; it falls through.
    policy = WorkspacePolicy(shell_default="ask", command_decider=lambda seg: "maybe")
    assert policy.decide_command("anything").action == "ask"


def test_merge_verdicts_most_restrictive_wins_and_keeps_its_reason() -> None:
    assert merge_verdicts() == Verdict("allow")
    assert merge_verdicts(Verdict("allow"), Verdict("ask", "why", ("s",))) == Verdict(
        "ask", "why", ("s",)
    )
    assert merge_verdicts(
        Verdict("ask", "a"), Verdict("deny", "no"), Verdict("allow")
    ) == Verdict("deny", "no")
    # Two asks: both reasons and both scopes are kept.
    assert merge_verdicts(
        Verdict("ask", "a", ("x",)), Verdict("ask", "b", ("y",))
    ) == Verdict("ask", "a; b", ("x", "y"))


def test_path_rule_ops_accepts_any_iterable() -> None:
    rule = PathRule("~/x", "allow", ops=("read",))
    assert rule.ops == frozenset({"read"})


# ---------------------------------------------------------------------------
# _path_matches helper
# ---------------------------------------------------------------------------


def test_path_matches_bare_pattern_hits_any_segment() -> None:
    assert _path_matches("sub/.env", ".env*")
    assert _path_matches("a/secrets/b", "secrets")
    assert not _path_matches("src/app.py", ".env*")


def test_path_matches_double_star_prefix_includes_the_root() -> None:
    # gitignore's ``**/foo``: any depth, the root included — and relative,
    # so it never reaches outside the workspace (see _pattern_matches).
    assert _path_matches(".env", "**/.env*")
    assert _path_matches("sub/.env.local", "**/.env*")
    assert not _path_matches("env.txt", "**/.env*")
    from lovia.workspace.policy import _pattern_matches

    assert not _pattern_matches("**/.env*", rel=None, abs_posix="/srv/.env")


def test_path_matches_slash_pattern_covers_subtree() -> None:
    assert _path_matches("build", "build")
    assert _path_matches("build/out.js", "build/*")


def test_path_matches_empty_pattern_never_matches() -> None:
    # A pattern that is only slashes normalizes to "" and must match nothing
    # (rather than matching every path).
    assert _path_matches("anything/at/all", "/") is False
    assert _path_matches("anything", "") is False
