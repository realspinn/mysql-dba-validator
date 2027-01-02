"""Dependabot only updates what .github/dependabot.yml lists, so a new language or
framework would be missed without anyone noticing. This fails when a tracked dependency
file has no entry."""

import fnmatch
import subprocess
from pathlib import Path, PurePosixPath

import yaml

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
    listed = {(entry["package-ecosystem"], entry["directory"]) for entry in yaml.safe_load(config)["updates"]}
    needed = set()
    for path in map(PurePosixPath, paths):
        for pattern, ecosystem in MANIFESTS.items():
            if fnmatch.fnmatchcase(path.name, pattern):
                folder = path.parent.as_posix()
                needed.add((ecosystem, "/" if folder == "." else "/" + folder))
    return sorted(needed - listed)


def repository_files(root):
    # -z: without it Git quotes a path with non-ASCII letters, which then matches nothing.
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, check=True, capture_output=True,
    ).stdout
    return [path for path in listing.decode("utf-8").split("\0") if path]


def test_every_dependency_file_is_updated_by_dependabot():
    paths = repository_files(ROOT)
    config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    blocks = "".join(
        f"\n  - package-ecosystem: {ecosystem}\n    directory: {folder}\n"
        "    schedule:\n      interval: monthly\n    open-pull-requests-limit: 3\n"
        for ecosystem, folder in uncovered(paths, config)
    )
    assert not blocks, "Add to .github/dependabot.yml under 'updates:':\n" + blocks


def test_a_new_language_is_reported():
    config = "updates:\n  - package-ecosystem: pip\n    directory: /\n"
    assert uncovered(["requirements.txt", "tools/go.mod", "README.md"], config) == [("gomod", "/tools")]


def test_a_comment_is_not_an_entry_and_quoted_values_are():
    config = (
        "updates:\n"
        '  - package-ecosystem: "npm"\n    schedule: {interval: monthly}\n    directory: "/web"\n'
        "  # package-ecosystem: cargo\n  # directory: /desktop\n"
    )
    assert uncovered(["web/package.json", "desktop/Cargo.toml"], config) == [("cargo", "/desktop")]


def test_a_manifest_in_a_folder_with_non_ascii_letters_is_found(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "outils-\u00e9").mkdir()
    (tmp_path / "outils-\u00e9" / "package.json").write_text("{}", encoding="utf-8")
    assert uncovered(repository_files(tmp_path), "updates: []") == [("npm", "/outils-\u00e9")]
