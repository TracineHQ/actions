"""Unit + integration tests for the cut-release bump logic."""

from __future__ import annotations

from pathlib import Path

import pytest
from bump import (
    BumpError,
    FileEdit,
    apply_edits,
    edit_marketplace_versions,
    edit_plugin_json_version,
    edit_pyproject_version,
    edit_uv_lock_version,
    main,
    parse_pyproject,
    plan_bump,
    roll_changelog,
)

# === parse_pyproject ======================================================


def test_parse_pyproject_returns_name_and_version() -> None:
    text = '[project]\nname = "tracine-convo"\nversion = "1.0.0"\n'
    assert parse_pyproject(text) == ("tracine-convo", "1.0.0")


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ('[project]\nname = "unterminated\n', "not valid TOML"),
        ('[tool.other]\nname = "x"\n', r"no \[project\] table"),
        ('[project]\nversion = "1.0.0"\n', "missing 'name' or 'version'"),
        ('[project]\nname = "x"\n', "missing 'name' or 'version'"),
    ],
)
def test_parse_pyproject_rejects_malformed_inputs(text: str, match: str) -> None:
    with pytest.raises(BumpError, match=match):
        parse_pyproject(text)


# === edit_pyproject_version ===============================================


def test_pyproject_version_bumps() -> None:
    text = '[project]\nname = "x"\nversion = "1.0.0"\ndescription = "y"\n'
    out = edit_pyproject_version(text, "1.1.0")
    assert 'version = "1.1.0"' in out
    assert 'description = "y"' in out


def test_pyproject_version_refuses_ambiguous_top_level_version() -> None:
    """A second `version = "..."` line at column 0 (e.g. another table whose
    first key is `version`) would also match the substitution regex. Refuse
    rather than silently bump the wrong field."""
    text = '[project]\nname = "x"\nversion = "1.0.0"\n\n[tool.poetry]\nversion = "9.9.9"\n'
    with pytest.raises(BumpError, match="exactly one top-level version"):
        edit_pyproject_version(text, "2.0.0")


def test_pyproject_version_rejects_malformed_toml_with_clear_message() -> None:
    with pytest.raises(BumpError, match="not valid TOML"):
        edit_pyproject_version('[project]\nname = "x', "1.1.0")


# === edit_uv_lock_version =================================================


_UV_LOCK_SAMPLE = """version = 1
requires-python = ">=3.12"

[[package]]
name = "httpx"
version = "0.27.0"

[[package]]
name = "tracine-convo"
version = "1.0.0"
source = { editable = "." }
"""


def test_uv_lock_bumps_only_project_entry() -> None:
    out = edit_uv_lock_version(_UV_LOCK_SAMPLE, "tracine-convo", "1.1.0")
    assert 'name = "tracine-convo"\nversion = "1.1.0"' in out
    assert 'version = "0.27.0"' in out  # other packages untouched


def test_uv_lock_handles_dependencies_array_inside_block() -> None:
    """Regression: a `dependencies = [...]` line between name and version
    contains `[` that naively breaks block-scoped regex matching."""
    text = """[[package]]
name = "tracine-convo"
version = "1.0.0"
source = { editable = "." }
dependencies = [
    "httpx>=0.27",
    "pyyaml>=6.0",
]
"""
    out = edit_uv_lock_version(text, "tracine-convo", "1.1.0")
    assert 'version = "1.1.0"' in out
    assert "dependencies = [" in out  # the array is preserved verbatim


def test_uv_lock_rejects_unknown_project() -> None:
    with pytest.raises(BumpError, match=r"could not find \[\[package\]\] block"):
        edit_uv_lock_version(_UV_LOCK_SAMPLE, "tracine-guard", "1.1.0")


def test_uv_lock_rejects_malformed_toml() -> None:
    with pytest.raises(BumpError, match="not valid TOML"):
        edit_uv_lock_version('[[package]\nname = "x"', "x", "1.1.0")


# === edit_plugin_json_version =============================================


def test_plugin_json_bumps_top_level_version() -> None:
    text = '{\n  "name": "convo",\n  "version": "1.0.0",\n  "description": "x"\n}\n'
    out = edit_plugin_json_version(text, "1.1.0")
    assert '"version": "1.1.0"' in out


def test_plugin_json_tolerates_alternate_indent() -> None:
    text = '{\n    "name": "convo",\n    "version": "1.0.0"\n}\n'
    out = edit_plugin_json_version(text, "1.1.0")
    assert '"version": "1.1.0"' in out


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ('{"name": "x", "version":}', "not valid JSON"),
        ('{"name": "x"}', "no top-level 'version' field"),
    ],
)
def test_plugin_json_rejects_malformed_inputs(text: str, match: str) -> None:
    with pytest.raises(BumpError, match=match):
        edit_plugin_json_version(text, "1.1.0")


# === edit_marketplace_versions ============================================


_MARKETPLACE_SAMPLE = """{
  "metadata": {
    "description": "TracineHQ catalog",
    "version": "1.0.0"
  },
  "plugins": [
    {
      "name": "convo",
      "version": "1.0.0",
      "source": "./"
    }
  ]
}
"""


def test_marketplace_bumps_both_metadata_and_plugin() -> None:
    out = edit_marketplace_versions(_MARKETPLACE_SAMPLE, "convo", "1.1.0")
    assert out.count('"version": "1.1.0"') == 2
    assert "1.0.0" not in out


def test_marketplace_refuses_wrong_plugin_name() -> None:
    with pytest.raises(BumpError, match="does not match plugin-name"):
        edit_marketplace_versions(_MARKETPLACE_SAMPLE, "guard", "1.1.0")


def test_marketplace_refuses_multi_plugin_catalog() -> None:
    """A multi-plugin catalog (TracineHQ/plugins shape) must not be auto-bumped."""
    multi = """{
  "metadata": {"version": "1.0.0"},
  "plugins": [
    {"name": "a", "version": "1.0.0"},
    {"name": "b", "version": "1.0.0"}
  ]
}
"""
    with pytest.raises(BumpError, match="single-plugin marketplaces only"):
        edit_marketplace_versions(multi, "a", "1.1.0")


def test_marketplace_rejects_malformed_json() -> None:
    with pytest.raises(BumpError, match="not valid JSON"):
        edit_marketplace_versions("{not json", "convo", "1.1.0")


# === roll_changelog =======================================================


_CHANGELOG_SAMPLE = """# Changelog

## [Unreleased]

### Added

- New feature X.

### Fixed

- Bug Y.

## [1.0.0] - 2026-01-01

Initial release.
"""


def test_roll_changelog_preserves_blank_lines_around_new_header() -> None:
    out = roll_changelog(_CHANGELOG_SAMPLE, "1.1.0", "2026-05-11")
    lines = out.splitlines()
    idx = lines.index("## [1.1.0] - 2026-05-11")
    assert lines[idx - 1] == ""
    assert lines[idx + 1] == ""


def test_roll_changelog_seeds_new_unreleased_with_templates() -> None:
    out = roll_changelog(_CHANGELOG_SAMPLE, "1.1.0", "2026-05-11")
    new_unreleased_start = out.index("## [Unreleased]")
    dated_release_start = out.index("## [1.1.0]")
    body = out[new_unreleased_start:dated_release_start]
    assert "### Added" in body
    assert "### Changed" in body
    assert "### Fixed" in body


def test_roll_changelog_inserts_blurb() -> None:
    out = roll_changelog(
        _CHANGELOG_SAMPLE, "1.1.0", "2026-05-11", blurb="Adds the foo and fixes the bar."
    )
    assert "Adds the foo and fixes the bar." in out
    dated_idx = out.index("## [1.1.0] - 2026-05-11")
    blurb_idx = out.index("Adds the foo")
    first_added = out.index("### Added", dated_idx + 1)
    assert dated_idx < blurb_idx < first_added


def test_roll_changelog_refuses_duplicate_version_header() -> None:
    text = "# Changelog\n\n## [Unreleased]\n\n### Added\n- x\n\n## [1.1.0] - 2026-01-01\n\n- y\n"
    with pytest.raises(BumpError, match=r"already has a `## \[1\.1\.0\]`"):
        roll_changelog(text, "1.1.0", "2026-05-11")


def test_roll_changelog_refuses_missing_unreleased() -> None:
    text = "# Changelog\n\n## [1.0.0] - 2026-01-01\n"
    with pytest.raises(BumpError, match=r"no `## \[Unreleased\]` section"):
        roll_changelog(text, "1.1.0", "2026-05-11")


def test_roll_changelog_refuses_empty_unreleased() -> None:
    text = "# Changelog\n\n## [Unreleased]\n\n## [1.0.0] - 2026-01-01\n"
    with pytest.raises(BumpError, match="section is empty"):
        roll_changelog(text, "1.1.0", "2026-05-11")


def test_roll_changelog_preserves_previous_releases() -> None:
    out = roll_changelog(_CHANGELOG_SAMPLE, "1.1.0", "2026-05-11")
    assert "## [1.0.0] - 2026-01-01" in out
    assert "Initial release." in out


# === FileEdit.diff =======================================================


def test_file_edit_diff_renders_unified_format() -> None:
    edit = FileEdit(path=Path("/x/y.toml"), before="a\nb\n", after="a\nB\n")
    diff = edit.diff()
    assert "/x/y.toml" in diff
    assert "-b" in diff
    assert "+B" in diff


def test_file_edit_diff_empty_when_unchanged() -> None:
    edit = FileEdit(path=Path("/x/y.toml"), before="a\n", after="a\n")
    assert edit.diff() == ""


# === plan_bump + apply_edits (integration) ================================


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    """A minimal managed-repo skeleton with all five indicator files."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "tracine-foo"\nversion = "1.0.0"\ndescription = "x"\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "tracine-foo"\nversion = "1.0.0"\nsource = { editable = "." }\n',
        encoding="utf-8",
    )
    plugin_dir = tmp_path / ".claude-plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text(
        '{\n  "name": "foo",\n  "version": "1.0.0",\n  "description": "x"\n}\n',
        encoding="utf-8",
    )
    (plugin_dir / "marketplace.json").write_text(
        '{\n  "metadata": { "version": "1.0.0" },\n  "plugins": [\n'
        '    {"name": "foo", "version": "1.0.0"}\n  ]\n}\n',
        encoding="utf-8",
    )
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- thing\n",
        encoding="utf-8",
    )
    return tmp_path


def test_plan_bump_returns_one_edit_per_indicator(fake_repo: Path) -> None:
    """All five indicator files should appear in the plan. Order matches the
    apply sequence — pyproject first so a re-bump aborts fast, CHANGELOG last
    so its dated header reflects write time."""
    edits = plan_bump(fake_repo, version="1.1.0", plugin_name="foo", today="2026-05-11")
    names = [e.path.name for e in edits]
    assert names == ["pyproject.toml", "uv.lock", "plugin.json", "marketplace.json", "CHANGELOG.md"]


def test_plan_bump_does_not_write_any_file(fake_repo: Path) -> None:
    """Pure-validation contract: plan never touches disk."""
    pyproject_before = (fake_repo / "pyproject.toml").read_text(encoding="utf-8")
    plan_bump(fake_repo, version="1.1.0", plugin_name="foo", today="2026-05-11")
    pyproject_after = (fake_repo / "pyproject.toml").read_text(encoding="utf-8")
    assert pyproject_before == pyproject_after


def test_apply_edits_writes_planned_changes(fake_repo: Path) -> None:
    edits = plan_bump(fake_repo, version="1.1.0", plugin_name="foo", today="2026-05-11")
    changed = apply_edits(edits)
    assert {p.name for p in changed} == {
        "pyproject.toml",
        "uv.lock",
        "plugin.json",
        "marketplace.json",
        "CHANGELOG.md",
    }
    assert 'version = "1.1.0"' in (fake_repo / "pyproject.toml").read_text(encoding="utf-8")
    assert "## [1.1.0] - 2026-05-11" in (fake_repo / "CHANGELOG.md").read_text(encoding="utf-8")


def test_apply_edits_skips_unchanged_files(tmp_path: Path) -> None:
    """No-op skip path: an edit whose before == after should not be written."""
    f = tmp_path / "a.txt"
    f.write_text("same", encoding="utf-8")
    mtime = f.stat().st_mtime_ns
    edit = FileEdit(path=f, before="same", after="same")
    assert apply_edits([edit]) == []
    assert f.stat().st_mtime_ns == mtime  # file untouched


def test_plan_bump_skips_missing_optional_files(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "tracine-foo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n- x\n",
        encoding="utf-8",
    )
    edits = plan_bump(tmp_path, version="1.1.0", plugin_name="foo", today="2026-05-11")
    assert {e.path.name for e in edits} == {"pyproject.toml", "CHANGELOG.md"}


def test_plan_bump_refuses_missing_changelog(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "tracine-foo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    with pytest.raises(BumpError, match="CHANGELOG"):
        plan_bump(tmp_path, version="1.1.0", plugin_name="foo", today="2026-05-11")


def test_plan_bump_refuses_missing_pyproject(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n- x\n",
        encoding="utf-8",
    )
    with pytest.raises(BumpError, match=r"pyproject\.toml"):
        plan_bump(tmp_path, version="1.1.0", plugin_name="foo", today="2026-05-11")


def test_plan_bump_refuses_re_bump_same_version(fake_repo: Path) -> None:
    apply_edits(plan_bump(fake_repo, version="1.1.0", plugin_name="foo", today="2026-05-11"))
    with pytest.raises(BumpError, match=r"already at version 1\.1\.0"):
        plan_bump(fake_repo, version="1.1.0", plugin_name="foo", today="2026-05-11")


def test_plan_bump_aborts_before_any_write_when_one_file_invalid(tmp_path: Path) -> None:
    """Half-bump guard: a broken plugin.json must abort before pyproject is touched."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "tracine-foo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    plugin_dir = tmp_path / ".claude-plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n- x\n",
        encoding="utf-8",
    )

    with pytest.raises(BumpError, match=r"plugin\.json is not valid JSON"):
        plan_bump(tmp_path, version="1.1.0", plugin_name="foo", today="2026-05-11")

    assert 'version = "1.0.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")


# === main (CLI) ===========================================================


def test_main_returns_2_on_invalid_semver(
    fake_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(
        [
            "--version",
            "1.0",
            "--repo",
            str(fake_repo),
            "--plugin-name",
            "foo",
            "--today",
            "2026-05-11",
        ]
    )
    assert rc == 2
    assert "X.Y.Z" in capsys.readouterr().err


def test_main_strips_v_prefix(fake_repo: Path) -> None:
    rc = main(
        [
            "--version",
            "v1.1.0",
            "--repo",
            str(fake_repo),
            "--plugin-name",
            "foo",
            "--today",
            "2026-05-11",
        ]
    )
    assert rc == 0
    assert 'version = "1.1.0"' in (fake_repo / "pyproject.toml").read_text(encoding="utf-8")


def test_main_returns_2_when_repo_is_not_a_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "not-a-dir"
    f.write_text("x")
    rc = main(["--version", "1.1.0", "--repo", str(f), "--plugin-name", "foo"])
    assert rc == 2
    assert "not a directory" in capsys.readouterr().err


def test_main_returns_1_on_bump_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "--version",
            "1.1.0",
            "--repo",
            str(tmp_path),
            "--plugin-name",
            "foo",
            "--today",
            "2026-05-11",
        ]
    )
    assert rc == 1
    assert "CHANGELOG" in capsys.readouterr().err


def test_main_dry_run_writes_nothing_and_emits_diff(
    fake_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (fake_repo / "pyproject.toml").read_text(encoding="utf-8")
    rc = main(
        [
            "--version",
            "1.1.0",
            "--repo",
            str(fake_repo),
            "--plugin-name",
            "foo",
            "--today",
            "2026-05-11",
            "--dry-run",
        ]
    )
    assert rc == 0
    after = (fake_repo / "pyproject.toml").read_text(encoding="utf-8")
    assert before == after
    out = capsys.readouterr().out
    assert "---" in out and "+++" in out  # unified-diff headers
    assert "-version" in out and "+version" in out


def test_main_emits_relative_paths_to_stdout(
    fake_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(
        [
            "--version",
            "1.1.0",
            "--repo",
            str(fake_repo),
            "--plugin-name",
            "foo",
            "--today",
            "2026-05-11",
        ]
    )
    assert rc == 0
    lines = capsys.readouterr().out.strip().splitlines()
    for line in lines:
        assert not Path(line).is_absolute(), f"absolute path leaked to stdout: {line}"
    assert "CHANGELOG.md" in lines
