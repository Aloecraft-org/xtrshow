# Getting Started

**xtrshow** is a CLI suite for extracting codebase context and applying surgical patches. It installs two commands: `xtrshow` (extraction) and `xtrpatch` (application).

## Installation

```bash
pip install xtrshow
```

Requires Python ≥ 3.8. Windows is supported (curses is bundled automatically).

Editing YAML files by path ([`! SET`, `! DEL`, `! APPEND`](#structured-edits--set--del--append)) is the one feature that needs another package. Add it with:

```bash
pip install "xtrshow[yaml]"
```

---

## 1. Extracting Code (`xtrshow`)

`xtrshow` opens a Terminal User Interface (TUI) to select files, then formats them into a dense, line-numbered Markdown block on stdout.

### Interactive Mode

```bash
xtrshow              # browse current directory
xtrshow path/to/dir  # browse a specific directory
```

**Keys:**

| Key | Action |
| --- | --- |
| `↑` / `↓` | Move cursor |
| `←` / `→` | Collapse/expand directory (or jump to parent/first child) |
| `Space` | Toggle selection |
| `a` / `A` | Select / deselect everything under the cursor |
| `p` or `Enter` | Confirm and export |
| `q` | Quit without output |

The status bar shows the running count and total size of your selection — useful for staying inside a model's context budget.

### CLI Flags

```bash
xtrshow --pattern ".py"     # filter by filename substring
xtrshow --max-depth 2       # limit recursion depth
xtrshow --clean             # omit line numbers (raw content)
xtrshow -o context.md       # write to a file instead of stdout
xtrshow --no-ignore         # show ignored dirs (.git, node_modules, ...)
xtrshow --no-meta           # omit the per-file metadata line
xtrshow --no-hash           # keep the metadata line, drop the sha256 digest
```

### File Metadata

Each exported file block includes a `# meta:` line under its header with the file's size, line count, modification date (plus creation date on platforms that track it — macOS and Windows; Linux doesn't expose true creation time), its permissions and owner, and a SHA-256 digest:

```
--- a/src/main.py
+++ b/src/main.py
# meta: 4.2 KB | 128 lines | modified 2026-08-26T10:32:11-04:00 | mode 0644 (rw-r--r--) | owner mike:staff | sha256 9f2b...c41e
```

This gives the LLM a sense of which files are freshest without costing more than a line of context. Pass `--no-meta` to omit it. The line starts with `#`, so it's inert if it ever ends up inside a patch file.

The digest is over the file's **raw bytes on disk**, not the line-numbered, newline-normalized text inside the fence. That means it matches `sha256sum src/main.py` and the checksums `xtrpatch` records under `.xtr/backup/`, so you can verify a paste by hand:

```bash
sha256sum src/main.py    # compare against the digest in the meta line
```

Its main job is identity, not integrity: re-export the same files after a round of edits and the model can compare digests to see which ones actually changed. Pass `--no-hash` to drop the digest while keeping the rest of the line.

### Re-Exporting (`--update`)

Every export saves your selection to `.xtr/manifest`. When you've changed code and want to send the same files back to the LLM, skip the TUI:

```bash
xtrshow --update > context.md
```

### Multi-File Export (`--multi`)

For pipelines that want one file per source file (e.g., RAG ingestion, or project-file uploads to a chat UI):

```bash
xtrshow --multi                 # writes to .xtrshow/
xtrshow --multi ./my_export_dir # custom directory
```

Paths are flattened (`src/main.py` → `src__main.py.xtr.md`).

### Printing the LLM Instructions (`-p`)

```bash
xtrshow -p
```

Prints the instruction block that teaches the model to reply in the Search & Replace format below. Paste it into your prompt once per session.

---

## 2. Applying Changes (`xtrpatch`)

`xtrpatch` reads a text file containing Search & Replace blocks and applies them. Matching is whitespace-normalized ("fuzzy"), so common LLM indentation errors don't cause failures.

### Basic Usage

```bash
# Save the LLM's reply to a file, then:
xtrpatch changes.patch

# If the patch has no file headers, supply the target explicitly:
xtrpatch target_file.py changes.patch
```

### Reading the Report

Each file gets a summary line and a per-hunk breakdown:

```
📄 src/app.py           ✅ SUCCESS (Δ+3 lines)
   1. ✅ @ Add timeout to foo      [Rep: 1, New: 1, Δ+0]
   2. 🧠 @ Default msg param       [Already Applied]
   3. ❌ @ Rename handler          [Block Not Found] ~Line 42
```

| Icon | Meaning |
| --- | --- |
| ✅ APPLIED | Hunk matched and was written |
| 🧠 SKIPPED | Replacement already present (patch re-run) |
| 🛑 BLOCKED | Tail context didn't match — wrong location, aborted |
| ⚡ CONFLICT | Overlaps an earlier hunk — skipped |
| ❌ FAILED | Search block not found |

On any failure, an **error report** (`.rpterr`) is written next to the backup, bundling the original file, the patch, and the log — paste it back to the LLM for self-correction.

### Safety & Versioning

`xtrpatch` never modifies a file without backing it up first.

* **Backups:** `.xtr/backup/<relative_path>/<filename>.orig`, then `.1.orig`, `.2.orig`, … on subsequent patches.
* **Patch archive:** the applied patch is stored alongside each backup (`<filename>.patch`).
* **External-edit detection:** a checksum of the post-patch state is recorded; if the file changes outside the patch loop, the next apply warns you.

Add `.xtr/` to your `.gitignore` — it holds the manifest, backups, the apply history, and `--multi` output.

Upgrading from 1.2 or earlier? The first run of either command folds the old
`.xtrpatch/`, `.xtrshow_manifest`, and `.xtrshow/` into `.xtr/` and says so. Your
revert history moves with it. An existing `.xtr/` is never overwritten.

### Reverting Changes

```bash
xtrpatch --revert                # undo the last apply
xtrpatch --history               # list recent applies and reverts
xtrpatch --revert src/main.py    # restore one file from its latest backup
xtrpatch --revert changes.patch  # same, for every file a patch names
```

A bare `--revert` undoes the most recent apply that is not undone yet. It does
not care which file the patch was in, so pasting every patch into one scratch
file works. Run it again to undo the apply before that.

It goes by `.xtr/history`, where every apply and revert adds one line: the files
it changed, their SHA-256 before and after, which blocks applied or failed, and
the backup each file got. So it restores exactly what that apply changed:

* After a **partial apply**, only files that actually changed are restored. A
  file where every block failed is left alone.
* A file the patch **created** is removed; one it **deleted** comes back.
* If a file has **changed since** the apply (you edited it, or another tool
  did), nothing is reverted:

  ```
  Not reverting #7, scratch.patch, 2026-12-03 15:10. Nothing was changed:
    ⚠️  src/app.py has changed since #7 was applied (expected a97208680ccf…, found b40aa8391ed8…).
  ```

  Undo the edit first, or restore that file from its backup with
  `xtrpatch --revert <file>`.

`--revert <file>` works as before: it restores the file's most recent backup,
whatever made it. Running it twice restores the same backup again.

### Committing with Git

Add `-gc` (`--git-commit`) and `xtrpatch` commits what it changed, on whatever branch is checked out:

```bash
xtrpatch -gc changes.patch
```

The commit holds only the files the patch changed. Backups under `.xtr/`, the patch file itself, and any other work in your tree, staged or not, are left out. The message is built from the patch's `@` comments:

```
[xtrpatch] Add timeout to foo (+2 more)

a.py
  - Add timeout to foo
  - Default msg param on bar
b.py
  - Set x to 2
old.py
  - Delete file
```

The subject is the first comment, plus a count of the rest. A patch with no comments gets `[xtrpatch] Patch a.py` or `[xtrpatch] Patch 3 files`. Paths are relative to the repository root.

| Flag | Effect |
| --- | --- |
| `-gc`, `--git-commit` | Commit the changed files on the current branch |
| `-gmp`, `--git-msg-prefix PREFIX` | Replace the `[xtrpatch] ` prefix (`-gmp ""` for none) |
| `--git-allow-dirty` | Commit target files whole, earlier uncommitted changes included |
| `--git-on-error ask\|commit\|skip` | What to do when some changes failed (default `ask`) |

The last three need `-gc`. Without `-gc`, `xtrpatch` never runs git.

**Checked before anything is written.** `xtrpatch -gc` stops, with no file touched, when git is not installed, you are not in a repository, a merge, rebase, cherry-pick or revert is in progress, or git has no `user.name` / `user.email` to commit with.

**Files that already have uncommitted changes.** Git commits whole files, so a target with earlier edits would carry them into the patch's commit. `xtrpatch` stops and asks instead:

```
Found uncommitted changes:
  src/app.py

Stash and commit? [y/N]
```

Answering `y` stashes those files, applies and commits the patch, and puts your changes back on top. Only the listed files are stashed. Three things to know:

* The patch is applied to the **committed** version of those files. If it was written against your uncommitted edits, some hunks may not match.
* If your changes and the patch touched the same lines, putting them back conflicts. The commit stands, the file gets conflict markers, and your changes stay in `git stash list` until you resolve it.
* It refuses if anything is already staged, or if a target is untracked. Commit or unstage first, or use `--git-allow-dirty`.

With no terminal attached there is nobody to ask, so it stops. Pass `--git-allow-dirty` to commit the earlier changes along with the patch.

**When some hunks fail.** `xtrpatch` asks whether to commit what did apply. A partial commit says so:

```
[xtrpatch] Add timeout to foo

a.py
  - Add timeout to foo

Not applied:
a.py
  - Rename handler
```

With no terminal it does not commit. `--git-on-error commit` and `--git-on-error skip` answer the question in advance. Either way the patch itself behaves as it always does: hunks that applied stay applied.

**Hooks** run as for any commit. If one rejects the commit, the changes are left applied and staged.

**Exit code.** With `-gc`, `xtrpatch` exits `0` when the commit was made or there was nothing to commit, and `1` when it stopped, did not commit because of failures, the commit failed, or stashed changes could not be put back cleanly.

**Reverting.** `--revert` takes the same flags and follows the same rules:

```bash
xtrpatch --revert -gc
```

```
[xtrpatch] Revert: Add timeout to foo (+2 more)

a.py
  - Add timeout to foo
  - Default msg param on bar
b.py
  - Set x to 2
```

The comments come from the history entry of the apply being undone (with `--revert <file>`, from the patch archived beside the backup), so the message describes the change actually undone even if a later patch touched the file.

A bare `--revert -gc` expects the apply it undoes to have been committed. If it was not, stashing would take it away and putting the stash back would return it, so it stops and says so. Revert without `-gc` in that case.

---

## 3. Patch File Specification

### Standard Block (Modify)

```text
--- a/path/to/target.py
@ optional one-line description of the change
<<<< LINE_HINT
[content to find]
====
[content to replace it with]
>>>>
```

* **Header:** `--- a/path/to/file`. Each hunk needs its own header — even a second hunk for the same file.
* **Annotation (optional):** `@ description`. Echoed in the apply report; strongly recommended, since it makes failures self-describing.
* **Start:** `<<<<`, optionally with a line hint: `<<<< 50` (near line 50) or `<<<< 50:60` (range). The hint is a disambiguation nudge — content matching decides. `<<` is accepted as a lenient opener; the closer must always be `>>>>`.
* **Search:** must match content exactly, but leading/trailing whitespace and blank lines are normalized.
* **Divider:** `====`.

If a search block matches more than one place and no hint is given, the hunk fails safe rather than guessing.

### Insertion

Empty search block + a line hint inserts at that line:

```text
--- a/app.py
@ Insert header comment at top
<<<< 1
====
# New header
>>>>
```

A hint past the end of file appends. Add a tail section (below) to anchor the spot robustly.

### File Creation

Empty search block, no hint, file doesn't exist:

```text
--- a/src/new_file.py
<<
====
print("Hello World")
>>>>
```

### File Deletion

Preferred shorthand:

```text
--- a/src/deprecated.py
! DELETE FILE
```

(The legacy form — empty search **and** empty replace — still works.) A backup is taken first, so deletion is revertable.

### Whole-File Replacement

To port a file to a new implementation, delete it and create it again in the
same patch. Both hunks name the same path, delete first:

```text
--- a/src/bootstrap.sh
! DELETE FILE

--- a/src/bootstrap.sh
<<<<
====
#!/bin/bash
apt-get update
>>>>
```

This reports ♻️ REWRITTEN and backs up the original, so it is revertable like
any other change. A create block on its own against a file that already exists
is refused instead: that shape is also what a hunk that lost its search text
looks like, and truncating the file to the replace body on that guess would
throw work away.

### Permissions and Ownership

`! CHMOD` and `! CHOWN` lines change a file's mode and owner. They go under the
file header and run after that file's blocks, so a new script can be created
and made executable in one patch:

```text
--- a/scripts/deploy.sh
<<<<
====
#!/bin/sh
make release
>>>>
! CHMOD +x

--- a/etc/app.conf
! CHMOD 640
! CHOWN root:app
```

`! CHMOD` takes octal (`755`, `0644`) or chmod-style symbolic modes (`+x`,
`u+x,g-w`, `go-rwx`, `a+X`). `! CHOWN` takes `user`, `user:group` or `:group`,
by name or numeric id; it usually needs root, and a refused chown fails that
file only. Each line reports `🔐 MODE old → new` or `👤 OWNER old → new`.

The file is backed up first along with its old mode and owner, so `--revert`
puts both back. Adding setuid, setgid or the sticky bit is refused unless you
pass `--allow-special-modes`.

### Renaming (`! REPLACE`)

`! REPLACE old => new` renames every occurrence of a name in one file. It goes
under the file header, like `! CHMOD`:

```text
--- a/src/client.py
@ Rename fetch_all to fetch_pages
! REPLACE fetch_all => fetch_pages
```

* **Literal.** `old` and `new` are plain text, not patterns. `a.b` matches only
  `a.b`.
* **Whole words.** `count` does not match inside `discount` or `count_total`.
  The edge is only required where `old` itself starts or ends with a letter,
  digit or underscore, so `! REPLACE -> => .` works too.
* **Case-sensitive**, and it does not know about strings or comments: every
  whole-word occurrence in the file changes.
* **One file per line.** A name used in three files needs the line under each
  of the three headers.
* **Spaces around `=>` are required.** The first ` => ` on the line separates
  the two sides.

It runs after that file's search/replace blocks and before `! CHMOD` /
`! CHOWN`, so blocks in the same patch are written against the old names and
whatever they add is renamed along with the rest. Several `! REPLACE` lines
run in the order written.

Each line reports `🔁 REPLACE old => new (N places)`. A line that matches
nothing is a failure, unless `new` is already present, which is reported as
🧠 Already Applied the way a re-run hunk is. A malformed line fails rather
than being skipped. The file is backed up first, so `--revert` undoes it.

### Structured Edits (`! SET`, `! DEL`, `! APPEND`)

In a JSON, XML or YAML file, a patch can name a value by where it is in the
document instead of quoting the text around it:

```text
--- a/package.json
@ Bump to 1.1.0 and add a lint script
! SET .version = "1.1.0"
! SET .scripts.lint = "eslint ."
! APPEND .keywords = "cli"
! DEL .scripts.prepublish

--- a/pom.xml
@ Move to JUnit 4.13.2
! SET //dependency[artifactId='junit']/version = 4.13.2
! APPEND /project/dependencies = <dependency><groupId>org.mockito</groupId><artifactId>mockito-core</artifactId></dependency>

--- a/.github/workflows/ci.yml
@ Test on 3.13 too, and lint
! APPEND .jobs.test.strategy.matrix.python-version = "3.13"
! APPEND .jobs.test.steps = {name: Lint, run: ruff check .}
```

A search/replace block breaks when the file is indented differently from what
the patch author pictured. These do not look at the formatting at all.

**Nothing else in the file changes.** The file is not parsed and written back.
xtrpatch finds the span of text the value occupies and rewrites that span, so
indentation, key order, comments, inline arrays, number spellings, line
endings, the XML declaration, attribute quotes, namespace prefixes, and YAML's
quoting, anchors and block scalars all stay byte-for-byte as they were. What
is added is laid out like its neighbours:
same indentation, same line endings, one line or several as the entry before
it is, and after a blank line where the entries before it are set apart by
one. A deleted element takes such a blank line with it.

JSON and XML are read from the file's content, not its name: a file that
starts with `<` is XML, and one that starts like JSON is JSON. So `.babelrc`,
`composer.lock`, `*.csproj` and `*.svg` all work. JSON with `//` and `/* */`
comments and trailing commas (`tsconfig.json`, `.vscode/settings.json`) is
read too. YAML has no first character to know it by, so it goes by name:
`.yaml` and `.yml`, plus any file that opens with `---`. TOML is not
supported yet and says so; use a block for it.

| | JSON and YAML | XML |
| --- | --- | --- |
| `! SET path = value` | Replaces the value, or adds the key at the end of its object. Missing objects on the way are created. | Replaces an element's text or an attribute's value. A missing element or attribute is created, and so are missing elements on the way. |
| `! DEL path` | Removes a key or an array item. | Removes an element or an attribute. |
| `! APPEND path = value` | Adds the value to the end of an array, creating the array if the key is missing. | Adds the XML as the last children of an element, creating the element if it is missing. |

**JSON paths** follow `jq`:

| Path | Means |
| --- | --- |
| `.name` | A key of the top-level object |
| `.scripts.build` | A key inside a key |
| `.items[0]`, `.items[-1]` | An array item, from the start or from the end |
| `.["odd key"]`, `.deps["@types/node"]` | A key that is not letters, digits, `_`, `$` or `-` |
| `.` | The whole document |

The value is JSON, on one line: `"text"`, `42`, `true`, `null`,
`["a", "b"]`, `{"k": 1}`. **Strings need their double quotes**;
`! SET .version = 1.2.0` is refused rather than guessed at.

**YAML** takes the JSON paths. The value is one line of YAML, which a JSON
value also is: `nginx:1.28`, `"1.28"`, `true`, `[main, dev]`,
`{name: Lint, run: ruff check .}`.

* **It needs one package.** Python's standard library has no YAML reader, so
  this is the one format with a dependency: `pip install "xtrshow[yaml]"`,
  which brings in `ruamel.yaml`. Without it a YAML directive fails with that
  command in the message, and the rest of the patch is applied as usual.
* **A value is written the way the patch writes it.** `= 1.10` is a number
  and `= "1.10"` is a string, and whether `= yes` is a string depends on the
  program that reads the file, so quote a string that could pass for
  something else. A `#` starts a comment in YAML: `= #fff` is refused, and
  `= "#fff"` is what was meant.
* **Mappings and lists are laid out the way the file lays them out.**
  `{name: Lint, run: ruff check .}` appended to a list of steps becomes a
  `- name: Lint` entry down the page at the file's own indentation, with the
  dashes where the file puts its dashes. A list the file writes as `[a, b]`
  stays on one line, and so does whatever the file writes on one line under
  the same key elsewhere.
* **A key with nothing after it** (`volumes:`) counts as empty, so keys and
  items can be added under it. So can `{}` and `[]`, which are opened up.
* **A file of several documents** takes the document's number first, counted
  from 0: `! SET [1].spec.replicas = 3`.
* **Anchors, aliases and tags.** `SET` on a value that carries an anchor
  (`&defaults`) keeps the anchor, so the aliases that point to it follow. A
  path does not go through an alias (`*defaults`) or a key that arrives by a
  merge (`<<`): change the value where it is defined, or `SET` the key
  itself to override it. An edit that would remove an anchor still in use is
  refused. A tag (`!Ref`) is part of the value, so write it in the new one.
* **Comments.** A comment on the line of a value stays where it is. Comments
  indented under a key belong to it: a new key goes below them, and `DEL`
  takes them with the key. A comment above a deleted key is left.
* **Very large files are slow.** Each directive reads the whole file twice,
  once to find the value and once to check the result, and the YAML reader is
  written in Python. A workflow or a compose file takes no time to speak of; a
  lockfile of 28,000 lines takes about six seconds a directive.

**XML paths** are a small subset of XPath:

| Path | Means |
| --- | --- |
| `/project/version` | An element, by name from the root |
| `//dependency` | An element anywhere in the document |
| `/project/modules/module[2]`, `[last()]` | By position among its siblings, counted from 1 |
| `//dependency[artifactId='junit']` | By the text of a child element |
| `//server[@id='prod']` | By an attribute (`[@id]` tests that it is there) |
| `//dependency[groupId='a' and artifactId='b']` | By two tests at once; `[..][..]` means the same |
| `//name[.='old']` | By its own text |
| `//server[@id='prod']/@port` | An attribute |
| `/project/*[1]` | `*` is any element |

* **A path has to match exactly one element.** `! SET //version = 2.0` in a
  build file with five `<version>` elements is refused with the count, not
  applied to all five.
* **Names are matched as written**, prefix included. There is no namespace
  resolution: the root of a `pom.xml` is `/project` even though it declares a
  default namespace, and an XSLT template is `//xsl:template`.
* **`SET` takes plain text** and escapes `&`, `<` and `>` for you. Quotes
  around the value are dropped, so `= 2.0` and `= "2.0"` are the same, and
  `= " padded "` keeps its spaces. An element that has child elements is
  refused: name one of the children.
* **`APPEND` takes XML written on one line.** An element that holds only other
  elements is opened up into the file's layout, one child per line.

**Running a patch twice is safe**, as it is for blocks. A `SET` to the value
already there, an `APPEND` of something the array or element already holds,
and a `DEL` of something already gone are reported as 🧠 Already Applied or
⏭️ Already Absent and change nothing. The exception is anything addressed by
position: `! DEL .items[0]` removes a different item each time it runs, and
`! SET //dep[version='1.0']/version = 2.0` cannot find its element once it has
worked. Prefer a selector the edit does not change. Likewise an `APPEND`
whose element a later directive goes on to change is no longer "already
there" the second time, and is added again: append the element as it should
end up.

Because `APPEND` skips a value that is already present, it cannot add a
deliberate duplicate. Use a block for that.

They run after that file's search/replace blocks and before `! REPLACE`,
`! CHMOD` and `! CHOWN`, in the order written, each seeing the result of the
one before. One that fails does not stop the others. The file is backed up
first, so `--revert` undoes them, and every result is parsed again before it
is written: if an edit would leave the file malformed, it is refused and the
file is left alone. For YAML, where a line one column out is still a valid
file that says something else, the whole result is compared with what the
directive asked for before it is written.

### Requiring a Commit (`! REQUIRES`)

A patch can say which commit it builds on:

```text
! REQUIRES 3f9c2ab

--- a/src/client.py
@ Use the new helper
...
```

Before writing anything, `xtrpatch` checks that the commit is your current
`HEAD` or an ancestor of it. If you have not pulled it yet, the patch is
refused with nothing applied:

```
This patch needs commit 3f9c2ab, which is not in your current branch. Pull or merge it first.
Pass --ignore-requires to apply anyway.
Nothing was applied.
```

* The value must be a commit hash, short or full. Branch and tag names are
  rejected, since they can point somewhere else on your machine.
* Put it on the first line. Several lines are allowed, and all must be met.
* It is checked whether or not you use `-gc`. Outside a git repository the
  requirement cannot be checked, which also stops the run.
* On a terminal you are asked `Apply anyway? [y/N]`. Otherwise pass
  `--ignore-requires`. You will want that after a squash merge or a rebase,
  where the change is present but the original hash is gone from history.
* `--revert` does not check it.

Versions of `xtrpatch` before this feature ignore the line.

### Section Deletion

Real search block, empty replace block.

### Tail Context (Lookahead)

A second `====` section declares lines that must appear **after** the match. If they don't, the hunk is 🛑 BLOCKED instead of applying in the wrong place:

```text
--- a/config.py
<<
version = 1
====
version = 2
====
debug = True
>>>>
```

### Wildcard Anchors (`~~~~`)

Inside a search block, `~~~~` skips interior lines so the model only has to reproduce stable anchors:

```text
--- a/app.py
@ Add timeout param without reciting the body
<<
def process(items):
~~~~
    return result
====
def process(items, timeout=30):
    return result
>>>>
```

| Form | Meaning |
| --- | --- |
| `~~~~` | Skip any number of lines |
| `~~~~4` | Skip up to 4 content lines |
| `~~~~=4` | Skip exactly 4 content lines |

Note: the matched span — anchors *and* skipped interior — is replaced by the replace block, so include everything you want to keep.