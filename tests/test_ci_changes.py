"""Tests for selective CI: .github/scripts/ci_changes.py and how ci.yml uses it."""

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
# .github is not an importable package name, so load the script by path.
spec = importlib.util.spec_from_file_location("ci_changes", ROOT / ".github" / "scripts" / "ci_changes.py")
ci_changes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_changes)

CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
JOBS = CI["jobs"]


def _plan(*paths, pull_request=True):
    """(the flags that are on, the focused test files)."""
    outputs = ci_changes.plan(list(paths), pull_request=pull_request)
    on = {flag for flag in ci_changes.FLAGS if outputs[flag] == "true"}
    return on, outputs["focused_tests"].split()


ALL = set(ci_changes.FLAGS)
APP = {"backend", "mysql", "windows", "macos"}
PAGES = {"frontend"}
SHIPPED_PAGES = {"frontend", "windows", "macos"}


# ----------------------------------------------------------------------------- what runs

@pytest.mark.parametrize("path", [
    "CONTRIBUTING.md", "README.md", "SECURITY.md", "VERIFICATION.md", "ARCHITECTURE.md",
    "connector/README.md", "web/README.md", "docs/public-demo.md", "docs/security/THREAT_MODEL.md",
    "docs/images/validator-dashboard.png",
])
def test_a_documentation_change_runs_nothing(path):
    assert _plan(path) == (set(), [])


@pytest.mark.parametrize("path, test", [
    ("RELEASING.md", "tests/test_release_macos.py"),
    ("site/_headers", "tests/test_public_site.py"),
    ("site/build.py", "tests/test_public_site.py"),
    ("render.yaml", "tests/test_public_demo.py"),
])
def test_a_file_that_a_test_reads_runs_only_that_test(path, test):
    assert _plan(path) == (set(), [test])


@pytest.mark.parametrize("path", ["web/src/home/home.ts", "frontend/app/home.html",
                                  "frontend/app/assets/home-abc123.js", "frontend/assets/fish-swim.webp"])
def test_a_page_that_is_not_packaged_runs_the_frontend_checks(path):
    on, tests = _plan(path)
    assert on == PAGES
    assert tests == sorted(ci_changes.PAGE_TESTS)


@pytest.mark.parametrize("path", ["frontend/app/index.html", "frontend/app/assets/index-abc123.css",
                                  "frontend/assets/favicon.svg"])
def test_a_packaged_page_also_builds_the_packages(path):
    on, tests = _plan(path)
    assert on == SHIPPED_PAGES
    assert "tests/test_frontend_served_page.py" in tests


def test_web_source_and_lockfile_run_the_frontend_checks():
    for path in ("web/src/app/App.tsx", "web/package.json", "web/package-lock.json", "web/vite.config.ts",
                 "web/tests/updates.test.mjs"):
        assert _plan(path)[0] == PAGES, path


@pytest.mark.parametrize("path", ["backend/main.py", "backend/parser.py", "backend/db.py",
                                  "backend/metadata.py", "backend/a_new_module.py"])
def test_a_backend_change_runs_tests_mysql_and_packages(path):
    assert _plan(path) == (APP, [])


def test_a_connector_change_skips_mysql_because_the_live_checks_do_not_use_it():
    assert _plan("connector/server.py") == (APP - {"mysql"}, [])
    for path in sorted((ROOT / "tests_mysql").glob("*.py")):
        assert not re.search(r"^\s*(from|import) connector", path.read_text(encoding="utf-8"), re.M), path


def test_a_python_test_change_runs_the_suite_only():
    assert _plan("tests/test_parser.py") == ({"backend"}, [])


@pytest.mark.parametrize("path", ["tests_mysql/live_mysql_checks.py", "tests_mysql/setup.sql",
                                  "docs/v2-live-validation/02-fixture.sql"])
def test_a_database_fixture_or_check_runs_mysql(path):
    assert _plan(path) == ({"mysql"}, [])


@pytest.mark.parametrize("path, packages", [
    ("release/installer/mysql-dba-validator.iss", {"windows"}),
    ("release/smoke_test_update.py", {"windows"}),
    ("release/requirements-build.txt", {"windows"}),
    ("desktop/src/main.rs", {"windows"}),
    ("release/build_macos.py", {"macos"}),
    ("release/requirements-build-macos.txt", {"macos"}),
    ("release/build_windows.py", {"windows", "macos"}),      # the macOS build imports its helpers
    ("release/smoke_test_artifact.py", {"windows", "macos"}),
    ("release/launcher.py", {"windows", "macos"}),
    ("release/a_new_script.py", {"windows", "macos"}),
])
def test_a_packaging_change_builds_the_platforms_it_can_affect(path, packages):
    assert _plan(path) == ({"backend"} | packages, [])


def test_the_licence_ships_in_both_packages():
    assert _plan("LICENSE") == ({"windows", "macos"}, [])


def test_dependencies_run_what_installs_them():
    assert _plan("requirements.txt") == (APP, [])


@pytest.mark.parametrize("path", [
    ".github/workflows/ci.yml", ".github/workflows/release-windows.yml", ".github/scripts/ci_changes.py",
    ".github/dependabot.yml", ".github/ACCESS.md", "pytest.ini", ".gitattributes",
])
def test_a_change_to_ci_itself_runs_everything(path):
    assert _plan(path) == (ALL, [])


@pytest.mark.parametrize("path", ["something.new", "Makefile", "docs/tool.py", ".env.example", "README.MD",
                                  "newdir/code.py"])
def test_an_unknown_path_runs_everything(path):
    assert _plan(path) == (ALL, [])


def test_one_unknown_path_among_documents_still_runs_everything():
    assert _plan("README.md", "newdir/code.py", "CONTRIBUTING.md") == (ALL, [])


def test_a_mixed_change_runs_the_union():
    on, tests = _plan("web/src/app/App.tsx", "tests_mysql/setup.sql", "CONTRIBUTING.md")
    assert on == {"frontend", "mysql"}
    assert tests == sorted(ci_changes.PAGE_TESTS)
    # The full suite covers the focused tests, so they aren't run twice.
    assert _plan("web/src/app/App.tsx", "backend/main.py", "RELEASING.md") == (ALL, [])


def test_unknown_or_empty_changes_run_everything():
    for paths in (None, []):
        outputs = ci_changes.plan(paths, pull_request=True)
        assert [outputs[flag] for flag in ci_changes.FLAGS] == ["true"] * 5


def test_a_push_never_builds_packages():
    assert _plan("backend/main.py", pull_request=False)[0] == {"backend", "mysql"}
    assert _plan("unknown", pull_request=False)[0] == ALL - {"windows", "macos"}


@pytest.mark.parametrize("name", ci_changes.MUST_EXIST)
def test_removing_a_file_that_must_exist_runs_the_test_that_checks_it(name, tmp_path, monkeypatch):
    assert (ROOT / name).is_file()
    monkeypatch.chdir(tmp_path)  # a checkout in which the file is gone
    assert "tests/test_homepage.py" in _plan(name)[1]
    (tmp_path / name).write_text("x", encoding="utf-8")
    assert _plan(name)[1] == []


# ----------------------------------------------------------------------------- the lists are complete

def test_every_listed_test_exists():
    for test in [*ci_changes.PAGE_TESTS, *(t for tests in ci_changes.FILE_TESTS.values() for t in tests)]:
        assert (ROOT / test).is_file(), test


def test_every_test_that_reads_the_pages_is_listed():
    reads_pages = re.compile(r'frontend_page|FRONTEND_DIR|WEB_DIR|/ "(web|frontend)"|packaged_frontend_files')
    missing = [name for name in sorted(f"tests/{p.name}" for p in (ROOT / "tests").glob("test_*.py"))
               if name != "tests/test_ci_changes.py" and name not in ci_changes.PAGE_TESTS
               and reads_pages.search((ROOT / name).read_text(encoding="utf-8"))]
    assert missing == []


def test_every_document_a_test_opens_by_name_is_listed():
    # Named only to check that they exist (tests/test_homepage.py).
    existence_only = set(ci_changes.MUST_EXIST)
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        if path.name == "test_ci_changes.py":
            continue
        for document in re.findall(r'ROOT / "([\w-]+\.md)"', path.read_text(encoding="utf-8")):
            if document not in existence_only:
                assert f"tests/{path.name}" in ci_changes.FILE_TESTS.get(document, ()), (path.name, document)


# ----------------------------------------------------------------------------- changed paths from git

def _git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, name, text="x\n"):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(tmp_path, "backend/engine.py", "print('engine')\n" * 20)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_a_pull_request_is_compared_with_its_base(repo):
    _git(repo, "checkout", "-qb", "topic")
    _commit(repo, "docs/guide.md")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "backend/other.py")  # main moved on: not part of the pull request
    _git(repo, "merge", "-q", "--no-ff", "topic", "-m", "merge")
    assert ci_changes.changed_paths("pull_request", "") == ["docs/guide.md"]


def test_a_renamed_file_counts_under_both_names(repo):
    _git(repo, "checkout", "-qb", "topic")
    (repo / "docs").mkdir()
    _git(repo, "mv", "backend/engine.py", "docs/engine.md")
    _git(repo, "commit", "-qm", "move")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "topic", "-m", "merge")
    paths = ci_changes.changed_paths("pull_request", "")
    assert sorted(paths) == ["backend/engine.py", "docs/engine.md"]
    assert ci_changes.plan(paths, pull_request=True)["backend"] == "true"


def test_a_push_is_compared_with_the_commit_before_it(repo):
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "a.md")
    _commit(repo, "web/b.ts")
    assert sorted(ci_changes.changed_paths("push", before)) == ["a.md", "web/b.ts"]


@pytest.mark.parametrize("event, before", [
    ("push", ""), ("push", "0" * 40), ("push", "1" * 40),  # new branch, or history rewritten
    ("pull_request", ""),                                  # HEAD is not a merge commit
    ("workflow_dispatch", ""),
])
def test_no_reliable_comparison_means_unknown(repo, event, before):
    assert ci_changes.changed_paths(event, before) is None


def test_a_git_failure_is_an_error_not_an_empty_change(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # not a repository
    monkeypatch.setattr(ci_changes, "_exists", lambda commit: True)
    with pytest.raises(subprocess.CalledProcessError):
        ci_changes.changed_paths("pull_request", "")


def test_detect_writes_outputs_and_keeps_file_names_out_of_them(repo, monkeypatch, capsys):
    name = "docs/\n::error::x.md"
    monkeypatch.setattr(ci_changes, "changed_paths", lambda event, before: [name])
    out = repo / "output"
    assert ci_changes.main(["detect"], {"EVENT_NAME": "pull_request", "GITHUB_OUTPUT": str(out)}) == 0
    assert out.read_text(encoding="utf-8").splitlines() == [
        "backend=false", "frontend=false", "mysql=false", "windows=false", "macos=false", "focused_tests="]
    assert not any(line.startswith("::") for line in capsys.readouterr().out.splitlines())


# ----------------------------------------------------------------------------- the gate

def _needs(*on, tests="", changes="success", **results):
    """toJSON(needs) for a run where the given flags are on and every job did as it should."""
    outputs = {flag: "true" if flag in on else "false" for flag in ci_changes.FLAGS}
    if tests:
        outputs["focused_tests"] = tests  # GitHub leaves an empty output out
    needs = {"changes": {"result": changes, "outputs": outputs}}
    for job, is_needed in ci_changes.JOBS.items():
        needed = is_needed({**outputs, "focused_tests": tests})
        needs[job] = {"result": results.get(job, "success" if needed else "skipped"), "outputs": {}}
    return needs


def _gate(needs) -> int:
    return ci_changes.main(["gate"], {"NEEDS_JSON": json.dumps(needs)})


@pytest.mark.parametrize("needs", [
    _needs(),                                          # documentation only: everything skipped
    _needs("frontend", tests="tests/test_homepage.py"),
    _needs("backend", "mysql", "windows", "macos"),
    _needs("macos"),
    _needs(*ci_changes.FLAGS),
])
def test_the_gate_passes_when_every_needed_job_succeeded(needs):
    assert _gate(needs) == 0


@pytest.mark.parametrize("job", list(ci_changes.JOBS))
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_the_gate_fails_when_a_needed_job_did_not_succeed(job, result):
    needs = _needs(*ci_changes.FLAGS, tests="tests/test_homepage.py", **{job: result})
    assert _gate(needs) == 1


@pytest.mark.parametrize("job", list(ci_changes.JOBS))
@pytest.mark.parametrize("result", ["failure", "cancelled", "success"])
def test_the_gate_fails_when_an_unneeded_job_was_not_skipped(job, result):
    assert _gate(_needs(**{job: result})) == 1


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_the_gate_fails_without_successful_change_detection(result):
    assert _gate(_needs(changes=result)) == 1


def test_the_gate_fails_on_missing_or_malformed_answers():
    missing = _needs()
    del missing["changes"]["outputs"]["mysql"]
    garbled = _needs()
    garbled["changes"]["outputs"]["backend"] = ""
    no_job = _needs()
    del no_job["frontend"]
    extra = {**_needs(), "new-job": {"result": "failure"}}
    for needs in (missing, garbled, no_job, extra, {}, {"changes": {"result": "success"}}, []):
        assert _gate(needs) == 1, needs
    assert ci_changes.main(["gate"], {}) == 1
    assert ci_changes.main(["gate"], {"NEEDS_JSON": "not json"}) == 1
    assert ci_changes.main(["nothing"], {}) == 2


# ----------------------------------------------------------------------------- ci.yml

def test_ci_always_starts_for_pull_requests_and_pushes():
    # PyYAML reads the bare key `on` as True. A paths filter would leave the required
    # check waiting for ever on the pull requests it excludes.
    assert CI["name"] == "CI"
    assert CI[True] == {"pull_request": {"branches": ["main"]}, "push": {"branches": ["main"]}}


def test_the_gate_job_covers_every_other_job_and_always_runs():
    gate = JOBS["gate"]
    assert gate["name"] == "CI gate" and "strategy" not in gate  # one fixed check name
    assert gate["if"] == "always()"
    assert set(gate["needs"]) == set(JOBS) - {"gate"} == {"changes", *ci_changes.JOBS}
    step = gate["steps"][-1]
    assert step["env"] == {"NEEDS_JSON": "${{ toJSON(needs) }}"}
    assert step["run"] == "python3 -I .github/scripts/ci_changes.py gate"
    assert "continue-on-error" not in json.dumps(CI)


def test_each_job_runs_exactly_when_the_gate_expects_it():
    conditions = {job: JOBS[job]["if"] for job in ci_changes.JOBS}
    assert conditions == {
        "test": "needs.changes.outputs.backend == 'true'",
        "frontend": "needs.changes.outputs.frontend == 'true'",
        "focused": "needs.changes.outputs.focused_tests != ''",
        "mysql": "needs.changes.outputs.mysql == 'true'",
        "package": "needs.changes.outputs.windows == 'true' || needs.changes.outputs.macos == 'true'",
    }
    for job in ci_changes.JOBS:
        assert JOBS[job]["needs"] == "changes", job
    assert JOBS["package"]["uses"] == "./.github/workflows/package-check.yml"
    outputs = JOBS["changes"]["outputs"]
    assert set(outputs) == {*ci_changes.FLAGS, "focused_tests"}
    for name, value in outputs.items():
        assert value == f"${{{{ steps.detect.outputs.{name} }}}}"


def test_the_python_suite_runs_on_all_three_platforms():
    assert JOBS["test"]["strategy"]["matrix"] == {"os": ["windows-latest", "macos-15", "ubuntu-24.04"]}


def test_only_pull_request_runs_are_cancelled_by_newer_ones():
    assert CI["concurrency"] == {
        "group": "ci-${{ github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }


def test_ci_uses_a_read_only_token_and_no_secrets():
    assert CI["permissions"] == {"contents": "read"}
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert not re.search(r"secrets\.\w|secrets:", text)
    for job in JOBS.values():
        assert "permissions" not in job
        for step in job.get("steps", []):
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
