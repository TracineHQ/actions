# Changelog

All notable changes to TracineHQ's shared actions will be documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `cut-release` composite action. Bumps `pyproject.toml`, `uv.lock`,
  `.claude-plugin/plugin.json`, and `.claude-plugin/marketplace.json`
  version fields, then rolls `CHANGELOG.md`'s `[Unreleased]` section
  into a dated release header with seeded `### Added` / `### Changed` /
  `### Fixed` templates for the next cycle. Caller workflow handles
  git, commit, tag, and publish.
- `cut-release` inputs: `version` (accepts `X.Y.Z` or `vX.Y.Z`),
  `plugin-name`, `blurb`, `blurb-file`, `date`, `dry-run`.
- `cut-release` outputs: `new-version`, `changed-files`.
- Plan/apply split inside `bump.py`: validation completes before any
  file is written, so a malformed indicator never leaves a half-bumped
  working tree.
- `tomllib` + `json.loads` structural validation for every file the
  action touches, with surgical regex substitution that preserves
  exact formatting.
- Refusal to run on multi-plugin marketplace catalogs (e.g. the
  existing `TracineHQ/plugins` shape).
- Unit + integration test suite for `bump.py`; CI integration job
  invokes `uses: ./cut-release` against a fixture and asserts on
  outputs + filesystem changes.
- Dev tooling locked via `uv.lock` and installed with `uv sync --frozen`
  in CI so dev-dependency resolution is reproducible run-to-run.

### Changed

### Fixed
