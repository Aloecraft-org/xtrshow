# xtrshow

<div align="center">

<img src="https://github.com/Aloecraft-org/xtrshow/blob/main/doc/icon.png" style="height:96px; width:96px;"/>

**Code Extraction & Patching Made Easy**

[![PyPI Version](https://img.shields.io/pypi/v/xtrshow.svg)](https://pypi.org/project/xtrshow/)
[![Python Versions](https://img.shields.io/pypi/pyversions/xtrshow.svg)](https://pypi.org/project/xtrshow/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

[![CI Status](https://github.com/Aloecraft-org/xtrshow/actions/workflows/main.yml/badge.svg)](https://github.com/Aloecraft-org/xtrshow/actions/workflows/main.yml)
[![Downloads](https://static.pepy.tech/badge/xtrshow)](https://pepy.tech/project/xtrshow)

</div>

`xtrshow` is a CLI suite that closes the loop between your local codebase and AI coding assistants (ChatGPT, Claude, Gemini, etc.). It removes the two biggest points of friction in AI-assisted development:

1. **Getting code INTO the LLM** — interactively select files and format them with line numbers so the model can anchor edits to exact locations.
2. **Getting code OUT of the LLM** — apply the model's changes safely, atomically, and reversibly, without copy-pasting dozens of snippets.

No API keys, no agents, no daemons. It works with any chat interface — including free tiers — because the "protocol" is just text.

## Installation

```bash
pip install xtrshow
```

Installs two commands: `xtrshow` (the extractor) and `xtrpatch` (the patcher).

It has no dependencies of its own. One feature is optional and has one: editing YAML files by path (`! SET`, `! DEL`, `! APPEND`) needs a YAML reader, which `pip install "xtrshow[yaml]"` adds.

## Quickstart: Extract → Prompt → Apply

**1. Extract context.** Select files in the TUI; the formatted output goes to stdout:

```bash
xtrshow | pbcopy        # macOS
xtrshow | xclip -sel c  # Linux
xtrshow | clip          # Windows
```

**2. Prompt.** Paste the context into your LLM along with the patch-format instructions:

```bash
xtrshow -p   # prints a copy-pasteable instruction block
```

**3. Apply.** Save the LLM's reply to a file and apply it:

```bash
xtrpatch changes.txt
```

Made a mistake? `xtrpatch --revert` undoes the last apply, whatever file the patch was in.

> **Tip:** Iterating on the same files? `xtrshow --update` re-exports your last selection without opening the TUI.

👉 **[Read the Full Getting Started Guide](doc/GETTING_STARTED.md)**

## Why not just use git diffs?

LLMs are unreliable at producing valid unified diffs — line numbers drift, context lines get hallucinated, and one bad hunk poisons the file. `xtrpatch` uses a **Search & Replace block** format designed around how models actually fail:

* **Fuzzy whitespace matching** absorbs the indentation errors models constantly make.
* **Wildcard anchors** (`~~~~`) let the model match on stable signatures and skip volatile interior lines.
* **Tail context** disambiguates near-duplicate blocks with a lookahead check.
* **Per-hunk annotations** (`@ why this change`) surface in the apply report, so failures are self-describing and feed straight back into the LLM for self-correction.

## Features

### `xtrshow` (The Extractor)

* **Interactive TUI:** fast, keyboard-driven file selection with directory expand/collapse and live size stats.
* **LLM-optimized output:** line-numbered content with `--- a/path` headers the patcher can target.
* **File metadata:** each export block carries a `# meta:` line with size, line count, modified/created dates, permissions (`mode 0755 (rwxr-xr-x)`), owner, and a SHA-256 digest so the model can tell at a glance whether it has already seen a file (`--no-meta` to omit the line, `--no-hash` for just the digest).
* **Smart filtering:** ignores `node_modules`, `.git`, build artifacts, and friends by default (`--no-ignore` to disable).
* **Re-export:** `--update` replays your last selection from the saved manifest.
* **Multi-file export:** `--multi` writes one file per selection — useful for RAG pipelines.
* **Prompt printer:** `-p` emits the LLM instruction block for the patch format.

### `xtrpatch` (The Patcher)

* **Safety first:** automatic, versioned backups in `.xtr/backup/` before every modification.
* **Checksum verification:** warns when a file was edited outside the patch loop since the last apply.
* **Conflict detection:** overlapping hunks are caught pre-flight and skipped, never blindly stacked.
* **Full lifecycle:** modify, insert, create files, delete sections, delete whole files (`! DELETE FILE`), replace a file wholesale (`! DELETE FILE` + a create block).
* **Renames:** `! REPLACE old => new` renames a whole word everywhere in a file, instead of a pile of one-line hunks.
* **Structured edits:** `! SET .version = "1.1.0"`, `! DEL` and `! APPEND` change a value in a JSON, XML or YAML file by its path (jq-style for JSON and YAML, XPath-style for XML) and leave the rest of the file byte-for-byte as it was. JSON and XML need no dependencies; YAML needs `pip install "xtrshow[yaml]"`.
* **Commit requirements:** a patch can start with `! REQUIRES <commit>`, and is refused until that commit is in your branch.
* **Permissions and ownership:** `! CHMOD +x` / `! CHMOD 644` and `! CHOWN user:group` lines under a file header, applied after that file's hunks and restored by `--revert`. Adding setuid/setgid/sticky bits needs `--allow-special-modes`.
* **Idempotent:** re-applying a patch detects already-applied hunks and skips them.
* **Error reports:** failed applies generate a `.rpterr` bundle (original + patch + log) you can paste straight back to the LLM.
* **Undo button:** `--revert` undoes the last apply, exactly the files it changed, and refuses if one has changed since. Run it again to undo the apply before. `--revert <file>` restores a file (or every file in a patch) from its latest backup.
* **Git commit:** `-gc` commits exactly the files the patch changed, with the patch's `@` comments as the message. Works with `--revert` too. Every git check runs before a file is touched.

## License

Apache 2.0