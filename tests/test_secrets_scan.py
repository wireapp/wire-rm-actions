"""scripts/secrets-scan.sh with the pinned gitleaks, on small repositories. The secrets are
made up when the tests run: none is written here."""

from __future__ import annotations

import os
import random
import re
import shutil
import string
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from conftest import copy_repo, git, init_repo, outputs

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/secrets-scan.sh"
UNKNOWN = "1" * 40
ENV_KEYS = ("COMMITS", "BASE_SHA", "HEAD_SHA", "REF_NAME", "DEFAULT_BRANCH", "CONFIG")
CUSTOM_RULE = """\
[[rules]]
id = "wire-test"
regex = '''wire-[0-9]{12}'''
"""


def _token(seed: int) -> str:
    """Shaped like a GitHub token, never a real one."""
    return "ghp_" + "".join(random.Random(seed).choices(string.ascii_letters + string.digits, k=36))


OLD, NEW = _token(1), _token(2)


class History(NamedTuple):
    repo: Path
    base: str
    leak: str
    head: str


def _commit(repo: Path, subject: str, files: dict[str, str | None]) -> str:
    for name, text in files.items():
        if text is None:
            (repo / name).unlink()
        else:
            (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> History:
    """dev holds an old secret; the branch adds one, then removes it."""
    repo = init_repo(tmp_path_factory.mktemp("template") / "repo")
    _commit(repo, "old", {"old.txt": f'token = "{OLD}"\n'})
    base = _commit(repo, "base", {"a.txt": "a\n"})
    git(repo, "update-ref", "refs/remotes/origin/dev", base)
    git(repo, "switch", "-q", "-c", "topic")
    leak = _commit(repo, "add", {"new.txt": f'token = "{NEW}"\n'})
    head = _commit(repo, "remove", {"new.txt": None})
    return History(repo, base, leak, head)


@pytest.fixture
def history(template: History, tmp_path: Path) -> History:
    return template._replace(repo=copy_repo(template.repo, tmp_path / "repo"))


def _run(repo: Path, **env: str) -> subprocess.CompletedProcess:
    clean = {
        k: v for k, v in os.environ.items() if k not in ENV_KEYS and not k.startswith(("GITHUB_", "GITLEAKS_"))
    }
    summary = repo.parent / "summary.md"
    summary.write_text("")
    result = subprocess.run(
        ["bash", str(SCRIPT)], cwd=repo, env={**clean, "GITHUB_STEP_SUMMARY": str(summary), **env},
        capture_output=True, text=True,
    )
    shown = result.stdout + result.stderr + summary.read_text()
    assert "ghp_" not in shown and "test@example.com" not in shown
    return result


def _found(result: subprocess.CompletedProcess, commits: int, findings: int) -> None:
    assert result.returncode == (1 if findings else 0), result.stdout + result.stderr
    assert outputs(result) == {"commits": str(commits), "findings": str(findings)}


# --- which commits -------------------------------------------------------------------


def test_a_secret_that_a_later_commit_removes_is_found(history: History):
    result = _run(history.repo, BASE_SHA=history.base, HEAD_SHA=history.head)
    _found(result, commits=2, findings=1)
    assert f"- github-pat in new.txt:1, commit {history.leak}" in result.stdout
    assert "old.txt" not in result.stdout
    assert "::error title=Secrets in the history::1 secret(s) in 2 commit(s)" in result.stdout
    summary = (history.repo.parent / "summary.md").read_text()
    assert f"| `github-pat` | `new.txt:1` | `{history.leak[:12]}` |" in summary


def test_only_the_new_commits_are_read(history: History):
    result = _run(history.repo, BASE_SHA=history.leak, HEAD_SHA=history.head)
    _found(result, commits=1, findings=0)
    assert "No secret found" in result.stdout


@pytest.mark.parametrize("env", [{"COMMITS": "all"}, {"BASE_SHA": ""}], ids=["asked for", "event without a base"])
def test_the_whole_history(history: History, env: dict[str, str]):
    _found(_run(history.repo, **{"BASE_SHA": history.base, "HEAD_SHA": history.head, **env}), commits=4, findings=2)


@pytest.mark.parametrize("before", ["0" * 40, UNKNOWN], ids=["new branch", "forced push"])
def test_an_unknown_previous_tip_compares_to_the_default_branch(history: History, before: str):
    result = _run(history.repo, BASE_SHA=before, HEAD_SHA=history.head, REF_NAME="topic", DEFAULT_BRANCH="dev")
    _found(result, commits=2, findings=1)
    assert "the commits of topic that dev does not have" in result.stdout


@pytest.mark.parametrize(
    "env",
    [{"REF_NAME": "dev", "DEFAULT_BRANCH": "dev"}, {"REF_NAME": "topic", "DEFAULT_BRANCH": "main"}, {}],
    ids=["the default branch itself", "not in the checkout", "not given"],
)
def test_an_unknown_previous_tip_and_nothing_to_compare_to(history: History, env: dict[str, str]):
    _found(_run(history.repo, BASE_SHA=UNKNOWN, HEAD_SHA=history.head, **env), commits=4, findings=2)


def test_no_commit_to_read(history: History):
    result = _run(history.repo, BASE_SHA=history.head, HEAD_SHA=history.head)
    _found(result, commits=0, findings=0)
    assert "No commit to read" in result.stdout


# --- what is read --------------------------------------------------------------------


def test_a_secret_that_a_merge_commit_adds(history: History):
    repo = history.repo
    git(repo, "switch", "-q", "-c", "other", history.base)
    _commit(repo, "side", {"side.txt": "side\n"})
    git(repo, "switch", "-q", "dev")
    trunk = _commit(repo, "trunk", {"trunk.txt": "trunk\n"})
    git(repo, "switch", "-q", "other")
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "dev")
    merge = _commit(repo, "merge", {"a.txt": f'token = "{NEW}"\n'})
    result = _run(repo, BASE_SHA=trunk, HEAD_SHA=merge)
    _found(result, commits=2, findings=1)
    assert f"in a.txt:1, commit {merge}" in result.stdout


def test_a_file_that_git_shows_no_diff_for_is_read(history: History):
    head = _commit(history.repo, "snapshot", {".gitattributes": "*.snap -diff\n", "page.snap": f'token = "{NEW}"\n'})
    result = _run(history.repo, BASE_SHA=history.head, HEAD_SHA=head)
    _found(result, commits=1, findings=1)
    assert "in page.snap:1" in result.stdout


def test_a_file_name_cannot_write_to_the_log_or_the_table(history: History):
    head = _commit(history.repo, "name", {"x\n::error::boom | `y`.txt": f'token = "{NEW}"\n'})
    result = _run(history.repo, BASE_SHA=history.head, HEAD_SHA=head)
    _found(result, commits=1, findings=1)
    assert not re.search(r"^\s*::error::boom", result.stdout, re.MULTILINE)
    assert r"`x?::error::boom \| ?y?.txt:1`" in (history.repo.parent / "summary.md").read_text()


# --- exceptions and configuration ----------------------------------------------------


def test_an_allow_comment_is_not_an_exception(history: History):
    head = _commit(history.repo, "allow", {"b.txt": f'token = "{NEW}" # gitleaks:allow\n'})
    _found(_run(history.repo, BASE_SHA=history.head, HEAD_SHA=head), commits=1, findings=1)


@pytest.mark.parametrize("form", ["the fingerprint of the log", "file:rule:line"])
def test_an_accepted_finding_passes(history: History, form: str):
    env = {"BASE_SHA": history.base, "HEAD_SHA": history.head}
    accepted = "new.txt:github-pat:1"
    if form != "file:rule:line":
        accepted = re.search(r"fingerprint: (.+)", _run(history.repo, **env).stdout)[1]
        assert accepted == f"{history.leak}:new.txt:github-pat:1"
    (history.repo / ".gitleaksignore").write_text(f"# a test key\n{accepted}\n")
    _found(_run(history.repo, **env), commits=2, findings=0)


@pytest.mark.parametrize(
    ("file", "env"), [(".gitleaks.toml", {}), ("other.toml", {"CONFIG": "other.toml"})], ids=["root", "input"]
)
def test_the_configuration_of_the_repository(history: History, file: str, env: dict[str, str]):
    (history.repo / file).write_text(CUSTOM_RULE)
    head = _commit(history.repo, "custom", {"b.txt": "wire-123456789012\n"})
    result = _run(history.repo, BASE_SHA=history.head, HEAD_SHA=head, **env)
    _found(result, commits=1, findings=1)
    assert "- wire-test in b.txt:1" in result.stdout


def test_the_environment_does_not_choose_the_configuration(history: History):
    (history.repo.parent / "none.toml").write_text('title = "no rule"\n')
    result = _run(
        history.repo, BASE_SHA=history.base, HEAD_SHA=history.head,
        GITLEAKS_CONFIG=str(history.repo.parent / "none.toml"), GITLEAKS_CONFIG_TOML='title = "no rule"',
    )
    _found(result, commits=2, findings=1)


# --- refused -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"COMMITS": "some"}, "commits must be new or all"),
        ({"BASE_SHA": "abc"}, "BASE_SHA 'abc' is not a full commit SHA"),
        ({"HEAD_SHA": "topic"}, "HEAD_SHA 'topic' is not a full commit SHA"),
        ({"HEAD_SHA": UNKNOWN}, f"commit {UNKNOWN} is not in the checkout"),
        ({"CONFIG": "missing.toml"}, "config 'missing.toml' does not exist"),
    ],
)
def test_refuses_what_it_cannot_read(history: History, env: dict[str, str], message: str):
    result = _run(history.repo, **{"BASE_SHA": history.base, "HEAD_SHA": history.head, **env})
    assert result.returncode == 1
    assert message in result.stderr
    assert outputs(result) == {}


def test_refuses_a_shallow_checkout(history: History, tmp_path: Path):
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{history.repo}", str(shallow)], check=True)
    result = _run(shallow, COMMITS="all")
    assert result.returncode == 1
    assert "set fetch-depth: 0" in result.stderr


def test_refuses_a_directory_that_is_not_a_checkout(tmp_path: Path):
    (tmp_path / "empty").mkdir()
    result = _run(tmp_path / "empty", GIT_CEILING_DIRECTORIES=str(tmp_path))
    assert result.returncode == 1
    assert "run actions/checkout first" in result.stderr


def test_refuses_a_git_that_cannot_ignore_the_attributes(history: History):
    old = history.repo.parent / "bin" / "git"
    old.parent.mkdir()
    old.write_text(f'#!/usr/bin/env bash\n[[ $1 != --attr-source=* ]] || exit 129\nexec "{shutil.which("git")}" "$@"\n')
    old.chmod(0o755)
    path = f"{old.parent}{os.pathsep}{os.environ['PATH']}"
    result = _run(history.repo, BASE_SHA=history.base, HEAD_SHA=history.head, PATH=path)
    assert result.returncode == 1
    assert "git 2.41 or later is needed" in result.stderr


@pytest.mark.parametrize(
    ("report", "error", "status"),
    [
        ("[]", "[git] fatal: Invalid revision range", 0),
        ("[]", "", 1),
        ("[{}]", "", 0),
        ("[]", "", 10),
        ("", "", 0),
        (None, "", 0),
    ],
    ids=["git failed", "gitleaks failed", "finding, exit 0", "no finding, exit 10", "empty report", "no report"],
)
def test_a_search_that_did_not_finish_never_passes(history: History, report: str | None, error: str, status: int):
    fake = history.repo.parent / "bin" / "gitleaks"
    fake.parent.mkdir()
    write = "" if report is None else f"printf '%s' '{report}' >\"$out\"\n"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'while (($#)); do [[ $1 != --report-path ]] || out=$2; shift; done\n'
        f"{write}printf '%s' '{error}' >&2\nexit {status}\n"
    )
    fake.chmod(0o755)
    path = f"{fake.parent}{os.pathsep}{os.environ['PATH']}"
    result = _run(history.repo, BASE_SHA=history.base, HEAD_SHA=history.head, PATH=path)
    assert result.returncode == 1
    assert "::error::" in result.stderr
    assert outputs(result) == {}
