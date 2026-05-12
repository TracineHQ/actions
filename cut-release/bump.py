"""Pure version-bump + CHANGELOG-roll logic for TracineHQ managed repos.

Two-phase model: `plan_bump` validates every file and computes the edits;
`apply_edits` writes them. Plan never writes; apply never validates. This
makes the half-bump-on-failure mode impossible — validation completes
before any file is touched — and makes `--dry-run` a no-op switch on the
apply step that emits unified diffs instead of writing.

Each parser uses stdlib `tomllib` / `json` for structural validation so
that error messages point at the actual problem (unterminated string,
trailing comma) instead of a regex-miss count. Substitutions are then
done with scoped regex so file formatting is preserved exactly — no
JSON reformat, no TOML key reorder.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


# === errors ===============================================================


class BumpError(RuntimeError):
    """Operator-visible failure. Caught and printed by `main`."""


# === planned edit =========================================================


@dataclass(frozen=True, slots=True)
class FileEdit:
    """One file the planner intends to rewrite. `path` is absolute."""

    path: Path
    before: str
    after: str

    def diff(self) -> str:
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=str(self.path),
                tofile=str(self.path),
                n=2,
            )
        )


# === pyproject.toml =======================================================


def parse_pyproject(text: str) -> tuple[str, str]:
    """Validate pyproject and return ``(project_name, current_version)``."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        msg = f"pyproject.toml is not valid TOML: {e}"
        raise BumpError(msg) from None
    project = doc.get("project")
    if not isinstance(project, dict):
        msg = "pyproject.toml has no [project] table"
        raise BumpError(msg)
    name = project.get("name")
    version = project.get("version")
    if not isinstance(name, str) or not isinstance(version, str):
        msg = "pyproject.toml [project] table is missing 'name' or 'version'"
        raise BumpError(msg)
    return name, version


def edit_pyproject_version(text: str, new: str) -> str:
    """Bump ``[project].version`` in pyproject.toml.

    Validation goes through tomllib; substitution is a scoped regex that
    matches the single top-level ``version = "..."`` line so formatting,
    comments, and key order are preserved.
    """
    parse_pyproject(text)  # raise BumpError on malformed TOML
    pattern = re.compile(r'^(version\s*=\s*)"[^"]+"\s*$', re.MULTILINE)
    matches = pattern.findall(text)
    if len(matches) != 1:
        msg = (
            f"expected exactly one top-level version line in pyproject.toml, "
            f"found {len(matches)} — version may live in a nested table"
        )
        raise BumpError(msg)
    return pattern.sub(rf'\g<1>"{new}"', text, count=1)


# === uv.lock ==============================================================

_UV_BLOCK_HEADER_RE = re.compile(r"^\[\[package\]\][ \t]*$", re.MULTILINE)
_UV_VERSION_LINE_RE = re.compile(r'^(version\s*=\s*)"[^"]+"\s*$', re.MULTILINE)


def edit_uv_lock_version(text: str, project_name: str, new: str) -> str:
    """Bump the project's own ``[[package]].version`` in uv.lock.

    The substitution is scoped to the single ``[[package]]`` block whose
    ``name`` matches ``project_name``. Slicing by block boundary before
    substitution means in-block ``dependencies = [...]`` arrays cannot
    confuse the regex (a real bug with naive whole-file matching).
    """
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        msg = f"uv.lock is not valid TOML: {e}"
        raise BumpError(msg) from None

    block_starts = [m.start() for m in _UV_BLOCK_HEADER_RE.finditer(text)]
    if not block_starts:
        msg = "uv.lock has no [[package]] entries"
        raise BumpError(msg)
    block_starts.append(len(text))  # sentinel for the last block's end

    name_re = re.compile(rf'^name\s*=\s*"{re.escape(project_name)}"\s*$', re.MULTILINE)
    target: tuple[int, int] | None = None
    for i in range(len(block_starts) - 1):
        block = text[block_starts[i] : block_starts[i + 1]]
        if name_re.search(block):
            target = (block_starts[i], block_starts[i + 1])
            break
    if target is None:
        msg = f"could not find [[package]] block for {project_name!r} in uv.lock"
        raise BumpError(msg)

    start, end = target
    block_text = text[start:end]
    new_block, count = _UV_VERSION_LINE_RE.subn(rf'\g<1>"{new}"', block_text, count=1)
    if count != 1:
        msg = (
            f"could not locate the version line for {project_name!r} in uv.lock — "
            f"regenerate with `uv sync` and retry"
        )
        raise BumpError(msg)
    return text[:start] + new_block + text[end:]


# === plugin.json ==========================================================


def edit_plugin_json_version(text: str, new: str) -> str:
    """Bump the top-level ``version`` field in ``.claude-plugin/plugin.json``."""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        msg = f"plugin.json is not valid JSON: {e}"
        raise BumpError(msg) from None
    if not isinstance(doc, dict):
        msg = "plugin.json top level must be an object"
        raise BumpError(msg)
    if "version" not in doc:
        msg = "plugin.json has no top-level 'version' field"
        raise BumpError(msg)

    # Tolerant key-format regex: any whitespace, any indent, but exactly
    # one match required so a future schema gaining a nested 'version'
    # field surfaces as an error rather than a silent miss-bump.
    pattern = re.compile(r'("version"\s*:\s*)"[^"]+"')
    matches = pattern.findall(text)
    if len(matches) != 1:
        msg = f"expected exactly one 'version' field in plugin.json, found {len(matches)}"
        raise BumpError(msg)
    return pattern.sub(rf'\g<1>"{new}"', text, count=1)


# === marketplace.json =====================================================


def edit_marketplace_versions(text: str, plugin_name: str, new: str) -> str:
    """Bump both ``metadata.version`` and the single plugin entry's ``version``.

    Multi-plugin catalogs (like a future ``TracineHQ/plugins`` shape) are
    explicitly refused.
    """
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        msg = f"marketplace.json is not valid JSON: {e}"
        raise BumpError(msg) from None
    if not isinstance(doc, dict):
        msg = "marketplace.json top level must be an object"
        raise BumpError(msg)

    metadata = doc.get("metadata")
    if not isinstance(metadata, dict) or "version" not in metadata:
        msg = "marketplace.json has no 'metadata.version' field"
        raise BumpError(msg)

    plugins = doc.get("plugins")
    if not isinstance(plugins, list):
        msg = "marketplace.json has no 'plugins' array"
        raise BumpError(msg)
    if len(plugins) != 1:
        msg = (
            f"cut-release supports single-plugin marketplaces only; "
            f"found {len(plugins)} plugin entries"
        )
        raise BumpError(msg)
    entry = plugins[0]
    if not isinstance(entry, dict) or entry.get("name") != plugin_name:
        msg = (
            f"the single plugin entry in marketplace.json does not match "
            f"plugin-name={plugin_name!r}"
        )
        raise BumpError(msg)

    pattern = re.compile(r'("version"\s*:\s*)"[^"]+"')
    matches = pattern.findall(text)
    expected = 2
    if len(matches) != expected:
        msg = (
            f"expected {expected} 'version' fields in marketplace.json "
            f"(metadata + plugin entry), found {len(matches)}"
        )
        raise BumpError(msg)
    return pattern.sub(rf'\g<1>"{new}"', text)


# === CHANGELOG.md =========================================================


def roll_changelog(text: str, version: str, today: str, blurb: str | None = None) -> str:
    """Roll ``[Unreleased]`` into ``[X.Y.Z] - YYYY-MM-DD`` and seed a fresh template.

    Result shape::

        ## [Unreleased]

        ### Added
        ### Changed
        ### Fixed

        ## [X.Y.Z] - YYYY-MM-DD

        <optional blurb>

        <previous [Unreleased] body, now under [X.Y.Z]>
    """
    if f"## [{version}]" in text:
        msg = f"CHANGELOG.md already has a `## [{version}]` header; pick a higher version"
        raise BumpError(msg)

    header_re = re.compile(r"^## \[Unreleased\][ \t]*$", re.MULTILINE)
    match = header_re.search(text)
    if not match:
        msg = "CHANGELOG.md has no `## [Unreleased]` section"
        raise BumpError(msg)

    start = match.end()
    next_header = re.search(r"^## \[", text[start:], re.MULTILINE)
    section_end = start + next_header.start() if next_header else len(text)
    body = text[start:section_end].strip()
    if not body:
        msg = (
            "CHANGELOG.md `[Unreleased]` section is empty — add entries under "
            "### Added / ### Changed / ### Fixed and re-run"
        )
        raise BumpError(msg)

    new_unreleased = "## [Unreleased]\n\n### Added\n\n### Changed\n\n### Fixed\n"
    release_header = f"## [{version}] - {today}"
    if blurb:
        release_header = f"{release_header}\n\n{blurb.strip()}"

    return header_re.sub(f"{new_unreleased}\n{release_header}", text, count=1)


# === plan / apply =========================================================


def plan_bump(
    repo_dir: Path,
    *,
    version: str,
    plugin_name: str,
    today: str,
    blurb: str | None = None,
) -> list[FileEdit]:
    """Validate every file and compute every edit. No writes.

    CHANGELOG existence is checked first so that a missing CHANGELOG
    aborts the run before any other file is touched in the apply step.
    """
    changelog = repo_dir / "CHANGELOG.md"
    if not changelog.is_file():
        msg = f"{changelog} not found — every managed repo must have a CHANGELOG"
        raise BumpError(msg)

    pyproject = repo_dir / "pyproject.toml"
    if not pyproject.is_file():
        msg = f"{pyproject} not found — every managed repo must have a pyproject.toml"
        raise BumpError(msg)

    pyproject_text = pyproject.read_text(encoding="utf-8")
    project_name, current = parse_pyproject(pyproject_text)
    if current == version:
        msg = (
            f"pyproject.toml is already at version {version}; "
            f"refusing to cut a release that's already cut"
        )
        raise BumpError(msg)

    edits: list[FileEdit] = [
        FileEdit(pyproject, pyproject_text, edit_pyproject_version(pyproject_text, version)),
    ]

    uv_lock = repo_dir / "uv.lock"
    if uv_lock.is_file():
        text = uv_lock.read_text(encoding="utf-8")
        edits.append(FileEdit(uv_lock, text, edit_uv_lock_version(text, project_name, version)))

    plugin_json = repo_dir / ".claude-plugin" / "plugin.json"
    if plugin_json.is_file():
        text = plugin_json.read_text(encoding="utf-8")
        edits.append(FileEdit(plugin_json, text, edit_plugin_json_version(text, version)))

    marketplace_json = repo_dir / ".claude-plugin" / "marketplace.json"
    if marketplace_json.is_file():
        text = marketplace_json.read_text(encoding="utf-8")
        edits.append(
            FileEdit(
                marketplace_json,
                text,
                edit_marketplace_versions(text, plugin_name, version),
            )
        )

    changelog_text = changelog.read_text(encoding="utf-8")
    # CHANGELOG ordering: last so the date in the header is computed close to
    # write time, and so any earlier-file failure aborts before we touch it.
    edits.append(
        FileEdit(changelog, changelog_text, roll_changelog(changelog_text, version, today, blurb))
    )

    return edits


def apply_edits(edits: list[FileEdit]) -> list[Path]:
    """Write each edit if it changes the file. Returns paths actually written."""
    changed: list[Path] = []
    for edit in edits:
        if edit.before != edit.after:
            edit.path.write_text(edit.after, encoding="utf-8")
            changed.append(edit.path)
    return changed


# === CLI entry point ======================================================


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bump version indicators and roll CHANGELOG for a managed repo.",
    )
    parser.add_argument("--version", required=True, help="new version (X.Y.Z or vX.Y.Z)")
    parser.add_argument(
        "--repo",
        default=".",
        help="repo root directory (default: current working dir)",
    )
    parser.add_argument(
        "--plugin-name",
        required=True,
        help="plugin name as it appears in marketplace.json (usually equals repo name)",
    )
    parser.add_argument(
        "--blurb",
        default=None,
        help="optional 1-sentence release intro paragraph",
    )
    parser.add_argument(
        "--today",
        default=None,
        help="date for the CHANGELOG header (defaults to today's UTC date)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print a unified diff per intended edit without writing any file",
    )
    args = parser.parse_args(argv)

    version = args.version.removeprefix("v")
    if not SEMVER_RE.match(version):
        print(f"error: version {args.version!r} must be X.Y.Z or vX.Y.Z", file=sys.stderr)
        return 2

    repo_dir = Path(args.repo).resolve()
    if not repo_dir.is_dir():
        print(f"error: --repo {repo_dir} is not a directory", file=sys.stderr)
        return 2

    today = args.today or datetime.now(tz=UTC).date().isoformat()

    try:
        edits = plan_bump(
            repo_dir,
            version=version,
            plugin_name=args.plugin_name,
            today=today,
            blurb=args.blurb,
        )
    except BumpError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if args.dry_run:
        for edit in edits:
            sys.stdout.write(edit.diff())
        return 0

    changed = apply_edits(edits)
    for p in changed:
        print(p.relative_to(repo_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
