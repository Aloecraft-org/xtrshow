# Features

## `xtrshow` (Context Extractor)

**xtrshow** is a Terminal User Interface (TUI) designed to rapidly select, compress, and format code context for Large Language Models.

### 🖥️ Interactive Interface
* **Tree View Navigation:** Browse file hierarchies naturally using arrow keys (`↑`, `↓`, `←`, `→`).
* **Visual Feedback:** Clear indicators for files (`📄`) vs directories (`📁`), selection status (`[×]`), and expansion state.
* **Quick Selection:** Toggle individual files or select entire directories recursively with `Space` or `a`/`A`.
* **Size Preview:** Real-time summary of selected file count and total size (KB/MB) to help manage LLM context window limits.

### 📤 Optimized Output
* **LLM-Friendly Formatting:** Wraps content in Markdown code blocks with language identifiers.
* **Line Numbers:** Automatically prefixes lines with numbers (e.g., ` 12: def func():`) to allow precise referencing by LLMs.
* **Clean Mode:** Optional `--clean` flag to output raw text without line numbers.
* **Multi-File Export:** The `--multi` option splits output into individual files (e.g., `.xtr/multi/src__main.py.xtr.md`) for RAG pipelines or specific upload requirements.

### 🔍 Filtering & Scope
* **Smart Ignores:** Automatically ignores common noise directories (`node_modules`, `.git`, `__pycache__`) via the `--ignore` flag.
* **Pattern Matching:** Filter visible files by name or extension using `--pattern` (e.g., `--pattern ".rs"`).
* **Depth Control:** Limit directory traversal depth with `--max-depth`.

---

## `xtrpatch` (Surgical Patcher)

**xtrpatch** is a robust patching tool designed specifically to handle the unpredictability of LLM-generated code.

### 🛡️ Safety & Versioning
* **Atomic Backups:** Every modification triggers a backup under the project's `.xtr/backup/` directory.
* **Versioning History:** Backups are versioned (e.g., `file.py.orig`, `file.py.1.orig`, `file.py.2.orig`), allowing you to step back through multiple changes.
* **Patch Archival:** The patch file used to create a change is archived alongside the backup (`file.py.1.patch`), linking the *cause* (the patch) to the *effect* (the backup).
* **Revert Capability:** `--revert` undoes the last apply. It goes by `.xtr/history`, a log of what each apply and revert actually changed, so it puts back only the files a run changed (a partial apply included), and refuses, changing nothing, if one of them has been edited since. Repeat it to undo earlier applies. `--revert <file>` still restores one file from its latest backup.
* **History:** `--history` lists the recent applies and reverts.

### 📦 Git Commit
* **One Step Apply and Commit:** `-gc` / `--git-commit` commits the files the patch changed on the current branch, and nothing else. Backups, the patch file, and unrelated work stay out.
* **Message From the Patch:** The patch's `@` comments become the commit message, grouped by file, behind a `[xtrpatch] ` prefix you can change with `-gmp`.
* **Checks First:** Missing git, no repository, a merge or rebase in progress, and no commit identity are all caught before any file is written.
* **Protects Uncommitted Work:** If a target file already has changes, xtrpatch offers to stash them around the commit rather than silently committing them.
* **Commit Requirements:** A patch can start with `! REQUIRES <commit>`. It is refused, with nothing written, until that commit is in the current branch, so a patch is never applied before the `git pull` it depends on. Works with or without `-gc`.
* **Honest Partial Commits:** When some hunks fail it asks before committing, and the message lists what did not apply.
* **Revert Too:** `--revert -gc` commits the restore and names the change it undid.

### 🧩 Robust Patching
* **Whitespace Insensitivity:** Uses "fuzzy" matching to ignore differences in indentation or blank lines, which LLMs often get wrong.
* **Line Hints:** Supports `<<<< START~END` syntax (e.g., `<<<< 50~55`) to help disambiguate identical code blocks found in multiple places.
* **Tail Context (Lookahead):** Supports a secondary `====` block to verify the code *following* the insertion point, ensuring patches are applied in exactly the correct location.
* **Whole-Word Renames:** `! REPLACE old => new` renames a name everywhere in a file. Literal and whole-word, so `count` never touches `discount`.
* **Structured Edits for JSON, XML and YAML:** `! SET <path> = <value>`, `! DEL <path>` and `! APPEND <path> = <value>` name a value by its path (`.scripts.build`, `//dependency[artifactId='junit']/version`, `.jobs.test.steps[0].uses`) instead of quoting text, so they do not care how the file is indented. Only the value's own span is rewritten: comments, key order, inline arrays, quoting, anchors, line endings, the XML declaration and namespace prefixes are untouched. Reads JSON with comments (`tsconfig.json`) and YAML files of several documents. JSON and XML use the standard library only; YAML needs the `xtrshow[yaml]` extra.
* **Idempotency Checks:** Detects if a patch has already been applied and skips it gracefully instead of breaking the file.

### ⚡ Full Lifecycle Management
* **Multi-File Support:** Apply changes to multiple files in a single pass from a single response.
* **File Creation:** Detects intent to create new files (via empty Search blocks).
* **File Deletion:** Detects intent to delete files (via empty Search AND empty Replace blocks), while still backing them up first.
* **Permissions and Ownership:** `! CHMOD +x` / `! CHMOD 644` and `! CHOWN user:group` lines under a file header, applied after that file's hunks and restored by `--revert`. Adding setuid, setgid or sticky bits needs `--allow-special-modes`.