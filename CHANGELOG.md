# Changelog

All notable changes to xtrshow are recorded here.

Generated from `CHANGELOG.yaml`, which is the source of truth --
edit that file, then run `technoproj-changelog generate`.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.5.0] - 2026-12-03

`v1.5.0`

xtrpatch can change a value in a JSON, XML or YAML file by naming
where it is, and a bare `--revert` undoes the last apply from a
history log. Windows is tested in CI, and what that first run found
is fixed. The core install still has no dependencies; YAML support
is the optional `xtrshow[yaml]` extra.

### Added

- `! SET <path> = <value>`, `! DEL <path>` and `! APPEND <path> =
  <value>` under a file header, for JSON and XML files. JSON paths
  are jq-style (`.a.b`, `.items[0]`) and also read files with
  comments and trailing commas, such as tsconfig.json; XML paths are
  a small XPath subset. Only the edited span of text changes, so
  indentation, key order, comments and line endings stay as they
  were, and new entries copy their neighbours' layout. Running a
  patch twice is a no-op, every result is parsed again before it is
  written, and `--revert` undoes the edits.
- The same three directives for YAML files (`.yaml`, `.yml`, or a
  leading `---`), with the JSON path syntax and the same
  text-preserving edits. This needs ruamel.yaml, installed by
  `pip install "xtrshow[yaml]"`. Without it a YAML directive fails
  with that install command while the rest of the patch applies.
  The core install still has no dependencies.
- A bare `xtrpatch --revert`, which undoes the most recent apply not
  yet undone, restoring only the files it changed. Every apply and
  revert appends a line to `.xtr/history`, and the revert refuses,
  changing nothing, when a file no longer holds what the apply left
  or its backup is gone. Repeating it walks further back.
  `--revert <file>` is unchanged.
- `--history`, which lists recent applies and reverts from
  `.xtr/history`.
- `xtrshow --prompt` prints the xtrshow version under the prompt's
  title, so a pasted prompt records which release it describes.

### Fixed

- Windows: text files are read and written as UTF-8 instead of the
  ANSI code page; output to a pipe or file no longer stops with a
  UnicodeEncodeError; `xtrshow --multi` writes absolute paths whose
  drive letter used to break the file name; `-gc` no longer prompts
  a process with no console; and `--revert` finds the backup of a
  deleted file on Python 3.9.
- A hunk keeps the file's line endings instead of writing the
  platform's, so an LF file no longer comes out CRLF on Windows and
  a CRLF file no longer comes out LF elsewhere.
- A reverted file gets a current modification time, so git and make
  see it as changed, and a revert no longer fails if setting that
  time does.
- Patch files are read however they were saved: a byte-order mark
  is skipped, UTF-16 (Windows PowerShell 5 redirection) is decoded,
  and other non-UTF-8 text falls back to the locale's encoding
  instead of stopping with a traceback.
- The docs no longer claim that repeating `--revert <file>` walks
  further back; the bare `--revert` does that.


## [1.4.0] - 2026-11-28

`v1.4.0`

xtrpatch can commit what it applies, check that a patch's base commit
is present, rename across a file, and set file mode and owner. Every
new behavior is opt-in, so existing patches and invocations work as
before.

### Added

- `-gc` / `--git-commit`, which commits exactly the files a patch (or
  `--revert`) changed, on the current branch, with the patch's `@`
  comments as the message. Every git check runs before a file is
  written. A target with uncommitted changes stops the run unless the
  user agrees to stash around the commit or passes
  `--git-allow-dirty`. `-gmp` / `--git-msg-prefix` replaces the
  `[xtrpatch] ` prefix, and `--git-on-error ask|commit|skip` decides
  what happens when some changes failed. Without `-gc` git is never
  run.
- `! REQUIRES <commit>` at the top of a patch. xtrpatch refuses the
  patch until that commit is HEAD or an ancestor of it, asking on a
  terminal; `--ignore-requires` applies anyway. Only hashes are
  accepted, and `--revert` does not run the check.
- `! REPLACE old => new` under a file header, which renames every
  whole-word, case-sensitive occurrence in that file and shares the
  file's backup, so `--revert` undoes it.
- `! CHMOD <mode>` and `! CHOWN <owner>` under a file header, applied
  after that file's hunks and restored by `--revert`. Adding setuid,
  setgid or sticky bits needs `--allow-special-modes`.
- `mode` and `owner` fields in each exported block's `# meta:` line.

### Changed

- `apply_changes` and `revert_file` return per-file results instead of
  `None`. Callers that ignored the return value are unaffected.
- The LLM prompt asset teaches the new directives and asks for `@`
  comments that read well on their own, since they can now become a
  commit message.


## [1.3.0] - 2026-08-29

`v1.3.0`

All project state moves under one `.xtr/` directory. Both commands
migrate a pre-1.3 layout on their first run, so no user action is
required and this is a minor rather than a major.

### Added

- Automatic migration on the first run of either command. Each entry
  moves only when its `.xtr/` counterpart does not already exist, so
  the migration is idempotent, resumable and cannot clobber existing
  state. Backups move rather than being left behind: stranding them
  under `.xtrpatch/` would silently break `--revert` for anyone with
  history.

### Changed

- `.xtrshow_manifest` is now `.xtr/manifest`, `.xtrpatch/` is now
  `.xtr/backup/`, and `.xtrshow/` is now `.xtr/multi/`. The backup
  tree keeps its own subdirectory rather than sitting at the root, so
  a project path named `manifest` or `multi` cannot collide with the
  state files.
- `.gitignore` collapses to `.xtr*`, covering the new directory and
  both legacy names.


## [1.2.0] - 2026-08-28

`v1.2.0`

Exported file blocks carry a SHA-256 digest, so a model reading the
context can tell whether it has already seen a file rather than
re-reading it to find out.

### Added

- A `sha256` field in each block's `# meta:` line. The digest covers
  the file's raw bytes on disk rather than the newline-normalized and
  line-numbered text inside the fence, so it equals both
  `sha256sum <file>` and the checksums xtrpatch already records. A
  failed digest read drops the field rather than the whole meta line.
- `--no-hash`, which keeps the meta line and omits just the digest.
  `--no-meta` still omits the line entirely.

### Changed

- The LLM prompt asset now describes the export format it reads, not
  only the patch format it writes. The costly omission predates the
  digest: content lines carry an `N:` line-number prefix and
  `normalize()` strips only whitespace, so a search block that keeps
  the prefix fails with "Block Not Found".


## [1.1.0] - 2026-08-25

`v1.1.0`

Per-file metadata in exports, and whole-file replacement by composing
the two primitives that already existed.

### Added

- A `# meta:` line under each exported file header carrying size, line
  count and modification date, plus creation date on platforms that
  track it. Linux exposes only inode-change time, so it is omitted
  there. The line starts with `#`, which xtrpatch's parser skips, so
  exports stay round-trip safe. Disable with `--no-meta`.
- Whole-file replacement via `! DELETE FILE` followed by a create
  block. Only delete-then-create is honoured: a lone create block
  against an existing file stays an error, because that shape is also
  what a hunk whose search text went missing looks like, and
  truncating the file on that guess would throw work away.

### Changed

- `get_version` moved to the package root so `repatch.py` no longer
  imports `cli.py`, which imports curses at module scope. The patcher
  now needs nothing beyond the standard library and runs on a
  curses-less interpreter.

### Fixed

- Absolute paths are handled correctly by xtrpatch.
- Hunks carrying no search block no longer report "Block Not Found",
  which described a search that never ran. They now report "Stray
  Delete Directive" or "Cannot Create, File Exists".


## [1.0.1] - 2026-07-25

`v1.0.1`

A version flag and shorter names for both commands.

### Added

- `-v` / `--version` on both xtrshow and xtrpatch.
- `xtsh` and `xtpa`, short aliases for `xtrshow` and `xtrpatch`.


## [1.0.0] - 2026-07-09

`v1.0.0`

The first release declared stable.

### Changed

- Checksum handling updated.
- An expanded README and getting-started guide.

### Fixed

- Argparse stability fixes.
- Empty files are handled correctly rather than treated as missing.


## [0.3.1] - 2026-06-30

`v0.3.1`

The LLM prompt becomes printable, and the docs become generated.

### Added

- `-p` / `--prompt`, which prints the bundled LLM prompt to stdout.
- `script/pydocgen.py`, a documentation generator, driven by the
  `docgen` make target.


## [0.3.0] - 2026-06-27

`v0.3.0`

Conflict detection, an update shortcut, and the first release
published by workflow rather than by hand.

### Added

- Checksum and block conflict detection in xtrpatch.
- `-u` / `--update`, a shortcut for re-exporting the last selection.
- Wildcard anchoring in the delete syntax.
- A GitHub Actions workflow that publishes to PyPI on a `v*` tag.
  Every earlier upload was made by hand, which is why the tags and the
  PyPI versions before this one do not correspond.

### Changed

- `apply_changes` refactored.
