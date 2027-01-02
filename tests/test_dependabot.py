"""Dependabot only updates what .github/dependabot.yml lists, so a new language or
framework would be missed without anyone noticing. This fails when a tracked dependency
file has no entry."""

import fnmatch
import re
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent

# File name pattern -> the Dependabot ecosystem that updates it.
MANIFESTS = {
    "package.json": "npm",
    "Cargo.toml": "cargo",
    "requirements*.txt": "pip",
    "pyproject.toml": "pip",
    "Pipfile": "pip",
    "go.mod": "gomod",
    "Gemfile": "bundler",
    "composer.json": "composer",
    "pom.xml": "maven",
    "build.gradle*": "gradle",
    "*.csproj": "nuget",
    "Dockerfile": "docker",
    "docker-compose*.yml": "docker-compose",
    "*.tf": "terraform",
    "pubspec.yaml": "pub",
    "Package.swift": "swift",
    "mix.exs": "mix",
    ".gitmodules": "gitsubmodule",
}


def uncovered(paths, config):
    listed = set(re.findall(r"package-ecosystem: (\S+)\s+directory: (\S+)", config))
    needed = set()
    for path in map(PurePosixPath, paths):
        for pattern, ecosystem in MANIFESTS.items():
            if fnmatch.fnmatchcase(path.name, pattern):
                folder = path.parent.as_posix()
                needed.add((ecosystem, "/" if folder == "." else "/" + folder))
    return sorted(needed - listed)


def test_every_dependency_file_is_updated_by_dependabot():
    paths = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    blocks = "".join(
        f"\n  - package-ecosystem: {ecosystem}\n    directory: {folder}\n"
        "    schedule:\n      interval: monthly\n    open-pull-requests-limit: 3\n"
        for ecosystem, folder in uncovered(paths, config)
    )
    assert not blocks, "Add to .github/dependabot.yml under 'updates:':\n" + blocks


def test_a_new_language_is_reported():
    config = "  - package-ecosystem: pip\n    directory: /\n"
    assert uncovered(["requirements.txt", "tools/go.mod", "README.md"], config) == [("gomod", "/tools")]
