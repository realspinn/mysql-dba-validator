"""Decide which CI jobs a change needs, and check that they ran.

Used twice by .github/workflows/ci.yml:

  detect  reads the changed paths from git and writes one output per job group to
          $GITHUB_OUTPUT;
  gate    reads those outputs and the job results ($NEEDS_JSON, the workflow's
          toJSON(needs)) and fails unless every job that was needed succeeded and
          every other job was skipped. "CI gate" is the required status check.

Every changed path is matched against RULES, first match wins. A path that no rule
matches runs everything, and so does anything that stops the comparison being
trusted. A git error fails the job, which fails the gate.

Standard library only; the workflow runs it with the runner's own python3.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys

# What a path can need.
BACKEND = "backend"    # the Python suite on Windows, macOS and Linux, and pip check
FRONTEND = "frontend"  # npm: type check, unit tests, build, committed build
MYSQL = "mysql"        # tests_mysql/ against a disposable MySQL 8.4
WINDOWS = "windows"    # build and smoke-test the Windows zip and installer
MACOS = "macos"        # build, audit and smoke-test the unsigned macOS app
FLAGS = (BACKEND, FRONTEND, MYSQL, WINDOWS, MACOS)

PACKAGES = {WINDOWS, MACOS}
ALL = set(FLAGS)

# Python tests that read the built pages or web/. They run on Linux when pages change
# and the full suite doesn't. tests/test_ci_changes.py checks that the list is complete.
PAGE_TESTS: tuple[str, ...] = tuple(f"tests/test_{name}.py" for name in (
    "connector_credentials", "connector_pairing_session", "consequence_map", "frontend_cache",
    "frontend_copy_summary", "frontend_diagnostics", "frontend_evidence_rendering",
    "frontend_served_page", "heartbeat", "homepage", "honest_assessment", "host_header",
    "public_demo", "public_site", "rate_limit_api", "release_macos", "release_packaging",
    "update_check",
))

# Documents and website files that tests read, and the tests that read them. A change
# to one runs only those tests. tests/test_ci_changes.py checks that the list is complete.
FILE_TESTS: dict[str, tuple[str, ...]] = {
    "RELEASING.md": ("tests/test_release_macos.py",),
    "render.yaml": ("tests/test_public_demo.py",),
    "site/*": ("tests/test_public_site.py",),
}

# Tests only check that these exist (tests/test_homepage.py), so editing one runs
# nothing, and removing or renaming one runs that test.
MUST_EXIST = ("README.md", "SECURITY.md", "VERIFICATION.md", "LICENSE")

# (pattern, needs). "*" matches across "/". First match wins.
RULES: tuple[tuple[str, frozenset], ...] = tuple((pattern, frozenset(needs)) for pattern, needs in (
    # CI itself and anything that changes how tests or checkouts behave.
    (".github/*", ALL),
    ("pytest.ini", ALL),
    (".gitattributes", ALL),
    ("release/check_pytest_skips.py", {BACKEND, MYSQL}),
    ("requirements.txt", {BACKEND, MYSQL} | PACKAGES),

    # Parts of docs/ are inputs, not documents.
    ("docs/v2-live-validation/*.sql", {MYSQL}),
    ("docs/homepage-fish/*.py", {BACKEND}),

    # Code. Listed before the documentation rules, so that a Markdown file among tests
    # or application code counts as code.
    ("backend/*", {BACKEND, MYSQL} | PACKAGES),
    ("connector/*.py", {BACKEND} | PACKAGES),  # the MySQL checks don't use the connector
    ("tests_mysql/*", {MYSQL}),
    ("tests/*", {BACKEND}),

    # Documentation.
    ("*.md", set()),
    ("docs/images/*", set()),

    # Frontend. Only the validator page and the favicon are packaged, not the homepage
    # (release/frontend_files.py).
    ("web/*", {FRONTEND}),
    ("frontend/app/home.html", {FRONTEND}),
    ("frontend/app/assets/home-*", {FRONTEND}),
    ("frontend/app/*", {FRONTEND} | PACKAGES),
    ("frontend/assets/favicon.svg", {FRONTEND} | PACKAGES),
    ("frontend/assets/*", {FRONTEND}),

    # Packaging that belongs to one platform. Everything else under release/ is shared.
    ("release/installer/*", {BACKEND, WINDOWS}),
    ("release/build_installer.py", {BACKEND, WINDOWS}),
    ("release/smoke_test_installer.py", {BACKEND, WINDOWS}),
    ("release/smoke_test_update.py", {BACKEND, WINDOWS}),
    ("release/mysql-dba-validator.spec", {BACKEND, WINDOWS}),
    ("release/mysql-dba-validator.ico", {BACKEND, WINDOWS}),
    ("release/requirements-build.txt", {BACKEND, WINDOWS}),
    ("release/README-WINDOWS.txt", {BACKEND, WINDOWS}),
    ("release/build_macos.py", {BACKEND, MACOS}),
    ("release/audit_macos.py", {BACKEND, MACOS}),
    ("release/smoke_test_macos.py", {BACKEND, MACOS}),
    ("release/mysql-dba-validator-macos.spec", {BACKEND, MACOS}),
    ("release/mysql-dba-validator.icns", {BACKEND, MACOS}),
    ("release/requirements-build-macos.txt", {BACKEND, MACOS}),
    ("release/README-MACOS.txt", {BACKEND, MACOS}),
    ("release/*", {BACKEND} | PACKAGES),
    ("desktop/*", {BACKEND, WINDOWS}),
    ("LICENSE", PACKAGES),

    # The hosted demo and website; covered by FILE_TESTS.
    ("site/*", set()),
    ("render.yaml", set()),
))


def needs_of(path: str) -> frozenset:
    for pattern, needs in RULES:
        if fnmatch.fnmatchcase(path, pattern):
            return needs
    return frozenset(ALL)


def file_tests_of(path: str) -> set:
    return {test for pattern, tests in FILE_TESTS.items() if fnmatch.fnmatchcase(path, pattern) for test in tests}


def plan(paths, *, pull_request: bool) -> dict:
    """The job outputs for a list of changed paths; None means they are unknown."""
    if paths is None or not paths:
        needed, tests = set(ALL), set()
    else:
        needed = set().union(*(needs_of(path) for path in paths))
        tests = set().union(*(file_tests_of(path) for path in paths))
        # The working directory is the checkout with the change applied.
        if any(path in MUST_EXIST and not os.path.exists(path) for path in paths):
            tests.add("tests/test_homepage.py")
    if FRONTEND in needed:
        tests.update(PAGE_TESTS)
    if BACKEND in needed:
        tests.clear()  # the full suite covers them
    if not pull_request:
        needed -= PACKAGES  # packages are built on pull requests only; tags build releases
    outputs = {flag: "true" if flag in needed else "false" for flag in FLAGS}
    outputs["focused_tests"] = " ".join(sorted(tests))
    return outputs


def _git(*args) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def _exists(commit: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True).returncode == 0


def changed_paths(event: str, before: str):
    """The changed paths, or None when there is nothing reliable to compare against.

    Pull requests: the checkout is GitHub's merge commit, whose first parent is the base
    branch, so HEAD^1..HEAD is what merging would change. Pushes: before..HEAD. Renames
    are reported as a removal and an addition, so both paths count.
    """
    if event == "pull_request":
        if not _exists("HEAD^2"):
            return None
        base = "HEAD^1"
    elif event == "push":
        if not before or set(before) == {"0"} or not _exists(before):
            return None
        base = before
    else:
        return None
    out = _git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
    return [name.decode("utf-8", "surrogateescape") for name in out.split(b"\0") if name]


def detect(environ) -> int:
    event = environ["EVENT_NAME"]
    paths = changed_paths(event, environ.get("BEFORE_SHA", ""))
    outputs = plan(paths, pull_request=event == "pull_request")
    if paths is None:
        print("No reliable comparison for this event: running every check.")
    else:
        print(f"{len(paths)} changed path(s):")
        for path in paths:
            needs = ", ".join(sorted(needs_of(path))) or "-"
            # ascii(): a file name cannot start a new log line or a workflow command.
            print(f"  {ascii(path)}: {needs}")
    lines = [f"{name}={value}" for name, value in outputs.items()]
    print("\n".join(lines))
    with open(environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")
    return 0


# --------------------------------------------------------------------------------- gate

# job id in ci.yml -> whether the outputs say it is needed
JOBS = {
    "test": lambda out: out[BACKEND] == "true",
    "frontend": lambda out: out[FRONTEND] == "true",
    "focused": lambda out: out["focused_tests"] != "",
    "mysql": lambda out: out[MYSQL] == "true",
    "package": lambda out: "true" in (out[WINDOWS], out[MACOS]),
}


def gate_problems(needs) -> list:
    """Why the run must not pass; empty when it may."""
    if not isinstance(needs, dict):
        return ["the job results are not readable"]
    changes = needs.get("changes") or {}
    if changes.get("result") != "success":
        return [f"change detection did not succeed (result: {changes.get('result')})"]
    outputs = changes.get("outputs") or {}
    bad = [flag for flag in FLAGS if outputs.get(flag) not in ("true", "false")]
    if bad or not isinstance(outputs.get("focused_tests", ""), str):
        return [f"change detection gave no usable answer for: {', '.join(bad) or 'focused_tests'}"]
    outputs = {**outputs, "focused_tests": outputs.get("focused_tests", "")}  # GitHub drops empty outputs
    problems = [f"{job}: not covered by the gate" for job in sorted(set(needs) - set(JOBS) - {"changes"})]
    for job, is_needed in JOBS.items():
        result = (needs.get(job) or {}).get("result")
        expected = "success" if is_needed(outputs) else "skipped"
        if result != expected:
            problems.append(f"{job}: expected {expected}, got {result}")
    return problems


def gate(environ) -> int:
    try:
        needs = json.loads(environ["NEEDS_JSON"])
    except (KeyError, ValueError):
        needs = None
    problems = gate_problems(needs)
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        for job, info in sorted(needs.items()):
            print(f"{job}: {info['result']}")
    return 1 if problems else 0


def main(argv, environ=os.environ) -> int:
    commands = {"detect": detect, "gate": gate}
    if len(argv) != 1 or argv[0] not in commands:
        print("usage: ci_changes.py detect|gate")
        return 2
    return commands[argv[0]](environ)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
