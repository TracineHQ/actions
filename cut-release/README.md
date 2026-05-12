# `cut-release` composite action

Bumps every version indicator a TracineHQ managed repo carries and rolls
`CHANGELOG.md`'s `[Unreleased]` section into a dated release header. Pure
text rewrites — no git, no network, no PyPI publishing. The caller wires
this action into a workflow that handles commit, tag, and publish.

## What gets bumped

| File | Field |
|---|---|
| `pyproject.toml` | top-level `[project].version` |
| `uv.lock` | the project's own `[[package]].version` (other packages untouched) |
| `.claude-plugin/plugin.json` | top-level `"version"` |
| `.claude-plugin/marketplace.json` | both `metadata.version` and the single plugin entry's `"version"` |
| `CHANGELOG.md` | `## [Unreleased]` → seeded `[Unreleased]` template + `## [X.Y.Z] - YYYY-MM-DD` |

Missing optional files (e.g. no `plugin.json`) are skipped. Missing
`CHANGELOG.md` or `pyproject.toml` aborts the run before any other file
is touched.

## Inputs

| Name | Required | Default | Description |
|---|---|---|---|
| `version` | yes | — | New version. Accepts `X.Y.Z` or `vX.Y.Z` (the leading `v` is stripped). |
| `plugin-name` | no | repo name | Plugin name as it appears in `marketplace.json`. |
| `blurb` | no | empty | Optional 1-sentence release intro paragraph inserted under the new release header. |
| `blurb-file` | no | empty | Path (relative to repo root) to a file whose contents become the blurb. Takes precedence over `blurb`. |
| `date` | no | today (UTC) | `YYYY-MM-DD` date for the CHANGELOG header. |
| `dry-run` | no | `false` | If `"true"`, plan and print intended changes without writing any file. |

## Outputs

| Name | Description |
|---|---|
| `new-version` | The version string after normalization (always `X.Y.Z`, no leading `v`). Use this for tag names. |
| `changed-files` | Newline-separated list of paths (relative to the repo root) that were rewritten. |

## Permissions

The action itself reads and writes only files inside the checked-out
workspace — it needs **no** `GITHUB_TOKEN` scopes. Declare:

```yaml
permissions: {}
```

at the job level for the step that uses this action. The surrounding
workflow steps that commit, tag, or publish need `contents: write` and
optionally `pull-requests: write`, declared at the workflow or job level
where those steps run.

## Usage

A minimum caller workflow:

```yaml
name: Release
on:
  workflow_dispatch:
    inputs:
      version:
        description: 'New version (X.Y.Z)'
        required: true

permissions:
  contents: write

jobs:
  cut:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: TracineHQ/actions/cut-release@v1
        id: bump
        with:
          version: ${{ inputs.version }}
      - name: Commit, tag, push
        env:
          NEW_VERSION: ${{ steps.bump.outputs.new-version }}
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git commit -am "Cut $NEW_VERSION release"
          git tag "v$NEW_VERSION"
          git push --follow-tags
```

The tag push then triggers each repo's existing tag-publish workflow
(typically `release.yml`).

## Commit-message convention

The recommended commit message is `Cut X.Y.Z release` (matches the
existing convo/guard history). A downstream tag-publish workflow can
detect a release commit via:

```bash
git log -1 --pretty=%s \
  | sed -nE 's/^Cut ([0-9]+\.[0-9]+\.[0-9]+) release$/\1/p'
```

This regex is the action's contract with downstream automation.

## Versioning policy

This action follows semantic versioning. Consumers should pin to a
major-version float (`@v1`) for automatic patch/minor updates, or to an
exact tag (`@v1.0.0`) for full immutability. For supply-chain hygiene,
pin third-party actions in your own workflows to commit SHAs (this
action does so for `actions/setup-python`).

### What counts as a breaking change

- Removing or renaming an input or output.
- Changing an output's shape (e.g. string → JSON).
- Changing the canonical commit-message format documented above.

### What does NOT count as breaking

- Adding a new input with a default.
- Adding a new output.
- Fixing a bug in the bump logic.
- Internal refactors that preserve the input/output contract.

## Caveats

Preconditions the action does NOT check; the caller is responsible:

- Working tree is clean.
- Branch is `main`.
- CI is green on the current commit.
- The new version is greater than the current version. The action only
  refuses re-bumping the *same* version; downgrades aren't blocked.

The action explicitly refuses to run on multi-plugin marketplace
catalogs (like the existing `TracineHQ/plugins` repo) — it's designed
for single-plugin managed repos only.
