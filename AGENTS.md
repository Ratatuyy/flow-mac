# Flow: working agreement

This is the source repository for Flow, a personal macOS download manager.
The owner has explicitly requested that completed changes be saved to the
private GitHub repository `Ratatuyy/flow-mac` after every logical change.

## Finish and save each change

1. Inspect `git status`, the current branch, remotes and applicable instructions
   before editing. Preserve unrelated work. The normal branch for this personal
   project is `main`; use a separate branch/PR for larger or riskier work when useful.
2. Implement one coherent change and run relevant checks. For application changes,
   run `python -m pytest -q` and `python -m ruff check flow tests --select F,B`.
   Validate browser JavaScript when editing it. Documentation-only changes need
   documentation/link/version checks, not a redundant full test run.
3. Review the exact staged diff and file list for credentials, personal data,
   unintended files and broken behavior. Never stage the whole parent workspace.
4. Commit the completed, verified change with a short, meaningful message, e.g.
   `fix(watch): retry interrupted cloud ranges`, `feat(queue): add file selection`
   or `docs: explain Google Drive setup`. Do not use messages like `commit`,
   `update`, `changes` or a timestamp alone. Do not invent earlier commit history.
5. Push the commit to this private repository without asking for routine approval
   again; this is the owner's standing instruction. Verify the remote branch SHA
   matches the local commit and inspect the result of GitHub checks when available.
   Do not force-push, rewrite published history or change repository visibility.
6. Report what changed, relevant checks and whether GitHub is synchronized. If
   authentication/network/check failures prevent completion, keep the work safe,
   state the exact unsynchronized or failing part, and never claim it was pushed.

Save at the end of each completed logical change, not after each keystroke.
Never automatically commit unfinished, broken or unrelated work. Do not install
background file watchers or automatic commits that bypass review and tests.

## Versions and releases

- Use semantic versions `MAJOR.MINOR.PATCH` and Git tags `vMAJOR.MINOR.PATCH`.
  PATCH is a compatible fix; MINOR adds compatible functionality; MAJOR introduces
  a deliberate breaking change or migration.
- Keep `pyproject.toml`, `flow/__init__.py` and visible version references aligned
  when preparing a release; record user-facing changes in `CHANGELOG.md`.
- Ordinary commits do not require a version bump, tag or GitHub Release. Put their
  release notes under `Unreleased` until a release is warranted.
- The owner authorizes the agent to decide when a release is useful: a meaningful
  feature, an important reliability fix, a breaking change or a tested group of
  improvements. Do not release for every small fix or wording change.
- Release only a tested, pushed commit with passing required checks. Create a tag
  on that exact commit and a GitHub Release with a clear title and user-facing
  changes, installation/update notes and material limitations. Never move an
  existing release tag. Source-only releases do not need personal diagnostic files
  or locally generated ZIP archives as assets.
- `v1.2.0` is the first GitHub release of the existing application, not a claim
  that earlier versions or commits were published here.

## Privacy and runtime data

- Never commit OAuth client secrets/tokens, cookies, rclone configuration, local
  access URLs containing tokens, SQLite databases/backups, download history,
  private media, personal diagnostics or account screenshots, even to this
  private repository. Respect `.gitignore`; do not use `git add -f` to bypass it.
- Runtime state stays in `~/Library/Application Support/Flow` (or an isolated
  `FLOW_HOME` for tests). Do not copy it into the repository.
- Use synthetic files and isolated state for automated tests. Do not delete or
  overwrite user files, reset settings or change external services just to pass tests.
- Existing invariants must hold: verify the destination before deleting a
  temporary/original file, keep sequential cloud transfers ordered, preserve
  originals on failure, and keep Flow Watch local and authenticated.

See [development](docs/DEVELOPMENT.md), [architecture](docs/ARCHITECTURE.md),
[Google Drive setup](docs/GOOGLE-DRIVE.md) and [release history](CHANGELOG.md).

## Project context

For cross-interface work, check [current status](docs/STATUS.md),
[product behavior](docs/PRODUCT.md), [design](docs/DESIGN.md) and
[decisions](docs/DECISIONS.md). The [roadmap](docs/ROADMAP.md) lists possible
follow-ups. It does not authorize changes outside the user's task. Keep these
notes aligned with decisions that affect future work. Keep account details,
personal screenshots, local paths and transient test logs outside the repository.

## Native menu changes

- Start with the [menu ownership map](docs/ARCHITECTURE.md#menu-map). Check
  both sides of any changed field, action, unit or timestamp. The worker owns
  transfers. The menu must never start a second engine or query peers itself.
- For Swift changes, run the [native fixture](docs/DEVELOPMENT.md#native-check)
  on a Mac when available. Linux CI does not run AppKit. Report that separately.
  Exercise a non-key panel, both directions of each fold and rapid reversal.
  Check intermediate frames as well as the final size. A settled screenshot
  will miss a transient height jump or a chart that disappears mid-collapse.
- Distinguish simulated input, a real controller with temporary state and an
  installed build. Check the active launcher and queue before an update.
  A restart must never resume an unrelated paused job.
