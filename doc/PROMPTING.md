# Prompting Guide

**xtrshow** and **xtrpatch** are designed to work with *any* Large Language Model (ChatGPT, Claude, Gemini, DeepSeek, etc.).

However, LLMs default to outputting standard `diff` files or rewriting whole files. To make `xtrpatch` work, instruct the model to use the **Search and Replace Block** format below.

---

## 1. Sharing Code

First, get your code into the LLM's context window.

1.  Run `xtrshow` in your terminal.
2.  Select the relevant files.
3.  Press `Enter` to output the formatted text.
4.  **Copy and Paste** the output directly into your chat prompt.

> **Tip:** On macOS/Linux, pipe directly to the clipboard:
> `xtrshow | pbcopy`
>
> Working on the same fileset again later? Re-export without reselecting:
> `xtrshow --update`

---

## 2. Prompt for LLMs

Tell the LLM **how** to format its output so `xtrpatch` can read it. Copy the block below into your prompt (or save it as a Custom Instruction / System Prompt):

````````md
# Agent Code Modification Format

- Output all changes as **Search/Replace Blocks**
- The entire response should be wrapped in one pair of **quadruple backticks** (````)
    + never triple backticks, even with multiple files or hunks.
- Hunk consists of,
    + a file header
    + comment (`@`), at least one per file
    + opening sequence w/ optional line hint
    + search block
    + replace block
    + optional tail context

**Operations:**

- **Modify:** search + replace.
- **Insert:** empty search + line hint (`<<<< 20`); add a tail line to anchor the spot.
- **Create file:** empty search block.
- **Delete section:** real search + empty replace.
- **Delete file:** `! DELETE FILE` on its own line (no block needed).
- **Replace file wholesale:** `! DELETE FILE`, then a create block for the same
  path. Use this instead of quoting a whole file into a search block.
- **Change permissions:** `! CHMOD <mode>` on its own line under the file header.
  Octal (`! CHMOD 755`) or chmod-style symbolic (`! CHMOD +x`, `! CHMOD u+x,g-w`).
- **Change owner:** `! CHOWN user:group` (or `user`, or `:group`) on its own line.
- `! CHMOD` / `! CHOWN` run after that file's blocks, so a create block followed by
  `! CHMOD +x` makes a new executable script. Only use them when asked or when a
  new file must be executable; never set setuid/setgid/sticky bits.
- **Rename across a file:** `! REPLACE old_name => new_name` on its own line under
  the file header. Literal, case-sensitive, whole words only, every occurrence in
  that file. Use it instead of a pile of one-line hunks. It runs after that
  file's blocks, so write those blocks with the names as they are now. Each file
  that uses the name needs its own line.
- **Edit JSON, XML or YAML by path:** to change a value in a JSON, XML or YAML
  file, name it instead of quoting the text around it. One directive per line
  under the file header: `! SET <path> = <value>`, `! DEL <path>`,
  `! APPEND <path> = <value>`.
    + JSON paths are jq-style: `.scripts.build`, `.items[0]`, `.["odd key"]`.
      Values are JSON, so strings need double quotes: `! SET .version = "1.2.0"`.
    + YAML takes the same paths, and a value written as one line of YAML:
      `! SET .services.web.image = nginx:1.28`,
      `! APPEND .jobs.test.steps = {name: Lint, run: ruff check .}`. Quote a
      string that would otherwise read as a number or a boolean, or that has a
      `#` in it. In a file of several `---` documents the path starts with the
      document's number, from 0: `[1].spec.replicas`.
    + XML paths are XPath-style and must match exactly one element:
      `/project/version`, `//dependency[artifactId='junit']/version`,
      `//server[@id='prod']/@port`. `SET` takes plain text; `APPEND` takes XML
      written on one line.
    + `SET` creates a key or element that is not there yet. `APPEND` adds to the
      end of an array or element. `DEL` removes a key, array item, element or
      attribute.
    + They run after that file's blocks. Use them for config values
      (`package.json`, `tsconfig.json`, `pom.xml`, `*.csproj`, a workflow or
      compose file); use blocks for everything else, TOML included.
- **Built on a specific commit:** if the patch only makes sense on top of a
  commit (one you made or were told about), put `! REQUIRES <commit hash>` on
  the first line, before any file header. Otherwise leave it out.

**Comments (`@`):**

- Give every file at least one `@` comment. A run of small hunks with one
  purpose (a rename, say) can share the comment on the first; a hunk that does
  something different gets its own.
- One line, imperative, about 60 characters or fewer, and clear on its own:
  `@ Add timeout to foo`, not `@ fix`, `@ update` or `@ step 2`.
- One `@` line per hunk. A second `@` line replaces the first.
- Lead with the main change: put the most important hunk first.
- `! DELETE FILE`, `! REPLACE`, `! SET`, `! DEL`, `! APPEND`, `! CHMOD` and `! CHOWN` take a
  comment on the line above.
  Say why a file is being deleted.
- For a wholesale replace, put the comment on the create block.

**Syntax (Illustration only. Not the output wrapper):**

    --- a/path/to/file.py
    @ describe the change
    <<<< LINE_HINT
    [code to find]
    ====
    [code to replace it with]
    ====
    [optional tail: line that must follow the match]
    >>>>

**Worked Example (this is what a real response looks like):**

``````
````
--- a/a.py
@ Add timeout to foo
<<<<
def foo():
====
def foo(timeout=30):
>>>>

--- a/a.py
@ Default msg param on bar
<<<< 11
def bar(msg):
====
def bar(msg=None):
>>>>

--- a/b.py
@ Set x to 2
<<<< 5:15
x = 1
====
x = 2
>>>>

--- a/b.py
@ Setup z in y builder
<<<<
# build y
y = builder.create_y() \
~~~~4
    .with_z() \
====
    .setup_z() \
>>>>


--- a/b.py
@ Setup j in i builder just before call to build()
<<<<
# build i
i = builder.create_i() \
    .with_j() \
    ~~~~=4
====
    .setup_j() \
====
    .build()
>>>>
````
``````

Worked Example Notes:

- search blocks must be an exact match (careful for whitespace and comments)
- each hunk has a comment explaining the change (at least one per file is required)
- response is wrapped in quadruple backticks
- output has multiple patches across multiple files
- search block w/o line hint: `<<<<`
- exact match: `<<<< 11`
- fuzzy match: `<<<< 5:15`
- exact wildcard: `~~~~=4` (exactly 4 lines)
- fuzzy wildcard: `~~~~4` (as many as 4 lines)

**Anchoring Tips:**
- Anchor on stable lines (e.g. function/class signatures, unique declarations)
- Keep search blocks minimal. (Avoid replacing entire functions just to tweak a few lines)
- If a block appears twice, add a neighboring line or set `LINE_HINT` to disambiguate.
- Indentation is normalized. Don't fret leading whitespace.
- `LINE_HINT` (e.g. `<<<< 50` or `<<<< 50:60`) is a fuzzy nudge; the content match decides.
- Each hunk — even a second one for the same file — needs its own `--- a/path` header. (use the real path found inside a code dump (e.g. `src/utils.py`), not the container filename.)
- Tail context is useful for disambiguating hunks

````````

---

## 3. Format Reference

Quick reference for each operation.

### Modify
```text
--- a/src/main.py
<<<< 10
def hello():
    print("Old")
====
def hello():
    print("New")
>>>>
```

### Wildcard (skip volatile interior)
```text
--- a/src/main.py
<<<< 10
def hello(name):
~~~~
    return greeting
====
def hello(name, formal=False):
    return greeting
>>>>
```

### Insert (empty search + hint + tail)
```text
--- a/src/main.py
<<<< 16
====
    x = 2
====
    return x
>>>>
```

### Create File
```text
--- a/src/new_helper.py
<<<<
====
def help_me():
    return True
>>>>
```

### Delete Section
```text
--- a/src/main.py
<<<<
    deprecated_call()
====
>>>>
```

### Delete File
```text
--- a/src/deprecated.py
@ Remove deprecated module, nothing imports it
! DELETE FILE
```

### Rename Across a File
```text
--- a/src/client.py
@ Rename fetch_all to fetch_pages
! REPLACE fetch_all => fetch_pages
```

Literal, case-sensitive and whole-word: `prefetch_all` and `fetch_all_v2` are
left alone. It runs after the file's other blocks.

### Edit JSON, XML or YAML by Path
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

--- a/.github/workflows/ci.yml
@ Test on 3.13 too, and lint
! APPEND .jobs.test.strategy.matrix.python-version = "3.13"
! APPEND .jobs.test.steps = {name: Lint, run: ruff check .}
```

Names the value instead of quoting it, so it does not depend on how the file
is formatted, and changes nothing else in the file. JSON paths are jq-style
and take JSON values; YAML takes the same paths and one line of YAML; XML
paths are XPath-style and take plain text. YAML needs
`pip install "xtrshow[yaml]"`. See
[Getting Started](GETTING_STARTED.md#structured-edits--set--del--append).

### Require a Commit
```text
! REQUIRES 3f9c2ab

--- a/src/client.py
...
```

First line of the patch. `xtrpatch` refuses to apply unless that commit is in
the current branch.

### Replace File Wholesale
Port a file to a new implementation without quoting the old one into a search
block. The delete and the create name the same path, in that order:

```text
--- a/src/bootstrap.sh
! DELETE FILE

--- a/src/bootstrap.sh
@ Port bootstrap from Alpine to Debian
<<<<
====
#!/bin/bash
apt-get update
>>>>
```

Put the `@` comment on the create block: it describes the new contents.

The order matters. A create block on its own against a file that already exists
is refused, because that is also what a block that lost its search text looks
like, and the file would be truncated to the replace body on a guess.

---

## 4. Advanced Workflows (Gemini Gems / Custom GPTs)

If you use Google Gemini or ChatGPT frequently, you can bake these instructions into a persistent "Persona" or "Gem."

We provide a comprehensive Developer Protocol designed for Gemini, including:

* State Management (Planning vs. Implementing)
* Output Protocols (Scratchpads, Memos)
* Full `xtrpatch` syntax integration

👉 **See [GEMINI.md](GEMINI.md) for the full system prompt.**