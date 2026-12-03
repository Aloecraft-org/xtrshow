#!/usr/bin/env python3

# ./xtrshow/repatch.py
# License: Apache-2.0 (disclaimer at bottom of file)
import sys
import re
import argparse
import json
import locale
import os
import shutil
import stat
from pathlib import Path

try:  # POSIX only; owner names and chown are unavailable elsewhere.
    import grp
    import pwd
except ImportError:  # pragma: no cover - Windows
    grp = pwd = None

from xtrshow import (
    XTR_DIRNAME,
    absolute,
    backup_root as default_backup_root,
    get_version,
    history_path,
    migrate_legacy_state,
    use_utf8_output,
)

# Subdirectory of .xtr/backup/ that mirrors targets living outside the cwd.
ABS_BACKUP_PREFIX = "_abs"

# `! CHMOD <mode>` / `! CHOWN <owner>` attribute directives.
ATTR_DIRECTIVE_RE = re.compile(r"^!\s*(CHMOD|CHOWN)\s+(\S+)\s*$", re.IGNORECASE)

# `! REPLACE old => new`: a literal, whole-word rename across one file.
REPLACE_DIRECTIVE_RE = re.compile(r"^!\s*REPLACE\b(.*)$", re.IGNORECASE)
REPLACE_ARGS_RE = re.compile(r"^\s+(\S.*?)\s+=>\s+(\S.*?)\s*$")

# `! SET <path> = <value>`, `! DEL <path>`, `! APPEND <path> = <value>`: an
# edit to a JSON, XML or YAML file that names a value by where it is in the
# document instead of quoting the text around it. See structedit.py.
STRUCT_DIRECTIVE_RE = re.compile(r"^!\s*(SET|DEL|APPEND)\b(.*)$", re.IGNORECASE)

# `! REQUIRES <commit>`: the patch builds on that commit.
REQUIRES_DIRECTIVE_RE = re.compile(r"^!\s*REQUIRES\s+(\S+)\s*$", re.IGNORECASE)
BLOCK_OPEN_RE = re.compile(r"^(?:<<<<|<<)\s*(\d+)?(?:[:~](\d+))?\s*$")

# setuid, setgid and sticky. A patch may not add these without
# --allow-special-modes: a model asking for setuid is almost never what the
# person running xtrpatch meant, and the cost of being wrong is high.
SPECIAL_MODE_BITS = stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX


def normalize(line):
    """Normalize line for comparison (strip whitespace)."""
    return line.strip()


def _parse_wildcard(line):
    """
    Parse a ~~~~ wildcard line. Returns (is_wildcard, max_lines, exact) or (False, None, None).
      ~~~~    -> (True, None,  False)  unbounded
      ~~~~4   -> (True, 4,     False)  up to 4 lines
      ~~~~=4  -> (True, 4,     True)   exactly 4 lines
    """
    stripped = line.strip()
    if not stripped.startswith("~~~~"):
        return False, None, None
    rest = stripped[4:]
    if not rest:
        return True, None, False
    if rest.startswith("="):
        try:
            return True, int(rest[1:]), True
        except ValueError:
            return False, None, None
    try:
        return True, int(rest), False
    except ValueError:
        return False, None, None


def _split_on_wildcards(lines):
    """
    Split a list of search/tail lines into segments separated by wildcard markers.
    Returns a list of (segment_lines, max_skip, exact) tuples, where max_skip/exact
    describe the wildcard that follows this segment (None if it's the last segment).
    """
    segments = []
    current = []
    for line in lines:
        is_wc, max_lines, exact = _parse_wildcard(line)
        if is_wc:
            segments.append((current, max_lines, exact))
            current = []
        else:
            current.append(line)
    segments.append((current, None, None))  # final segment, no trailing wildcard
    return segments


def _match_segment(file_lines, file_idx, seg_lines):
    """
    Match a list of non-wildcard lines against file_lines starting at file_idx,
    skipping blank lines in the file (existing fuzzy behaviour).
    Returns the file index after the last matched line, or None on failure.
    """
    norm_seg = [normalize(l) for l in seg_lines if normalize(l)]
    seg_idx = 0
    while seg_idx < len(norm_seg):
        if file_idx >= len(file_lines):
            return None
        norm_file = normalize(file_lines[file_idx])
        if not norm_file:
            file_idx += 1
            continue
        if norm_file != norm_seg[seg_idx]:
            return None
        file_idx += 1
        seg_idx += 1
    return file_idx


def _match_wildcard(file_lines, file_idx, next_seg_lines, max_skip, exact):
    """
    After a wildcard marker, advance file_idx until the first line of next_seg_lines
    matches, respecting max_skip and exact constraints.

    ~~~~     (max_skip=None, exact=False): scan to EOF
    ~~~~4    (max_skip=4,    exact=False): next anchor within 4 lines (positions +1..+4+1)
    ~~~~=4   (max_skip=4,    exact=True):  next anchor at exactly position +4+1

    Returns the file index AT the start of the next segment, or None on failure.
    """
    norm_next = [normalize(l) for l in next_seg_lines if normalize(l)]
    # An empty final segment after a wildcard is always fine — wildcard consumed to EOF
    if not norm_next:
        return file_idx

    first_anchor = norm_next[0]

    if exact:
        # Must match at exactly file_idx + max_skip + 1 (skip exactly max_skip lines)
        target = file_idx + max_skip
        # Advance past blank lines to land on a content line at or after target
        pos = file_idx
        content_seen = 0
        while pos < len(file_lines):
            if normalize(file_lines[pos]):
                if content_seen == max_skip:
                    if normalize(file_lines[pos]) == first_anchor:
                        return pos
                    return None
                content_seen += 1
            pos += 1
        return None

    # Bounded or unbounded: scan forward up to max_skip content lines
    content_skipped = 0
    pos = file_idx
    while pos < len(file_lines):
        if max_skip is not None and content_skipped > max_skip:
            return None
        norm_line = normalize(file_lines[pos])
        if norm_line:
            if norm_line == first_anchor:
                return pos
            content_skipped += 1
        pos += 1
    return None


def find_match(file_lines, search_lines, start_hint=None):
    """Find the best match for search_lines in file_lines, supporting ~~~~ wildcards."""
    segments = _split_on_wildcards(search_lines)

    # Fast path: no wildcards — filter empty segments and use original logic
    has_wildcards = len(segments) > 1 or any(
        _parse_wildcard(l)[0] for l in search_lines
    )

    if not has_wildcards:
        norm_search = [normalize(l) for l in search_lines if normalize(l)]
        if not norm_search:
            return None

        candidates = []
        for i in range(len(file_lines)):
            if normalize(file_lines[i]) != norm_search[0]:
                continue
            file_idx = _match_segment(file_lines, i, search_lines)
            if file_idx is not None:
                candidates.append((i, file_idx))

        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        if start_hint is not None:
            return min(candidates, key=lambda x: abs((x[0] + 1) - start_hint))
        print(f"Error: Ambiguous match. Found {len(candidates)} instances of block.")
        return None

    # Wildcard path: find all candidate start positions using the first segment
    first_seg, first_max, first_exact = segments[0]
    norm_first = [normalize(l) for l in first_seg if normalize(l)]

    candidates = []

    # Determine candidate start positions
    if norm_first:
        starts = [
            i
            for i in range(len(file_lines))
            if normalize(file_lines[i]) == norm_first[0]
        ]
    else:
        # Search block starts with a wildcard — every line is a candidate start
        starts = list(range(len(file_lines)))

    for start in starts:
        # Match first segment
        if norm_first:
            file_idx = _match_segment(file_lines, start, first_seg)
            if file_idx is None:
                continue
        else:
            file_idx = start

        # Walk through remaining wildcard + segment pairs
        ok = True
        for seg_idx in range(len(segments) - 1):
            seg_lines, max_skip, exact = segments[seg_idx]
            next_seg_lines = segments[seg_idx + 1][0]

            # Advance past the wildcard to find the next segment
            file_idx = _match_wildcard(
                file_lines, file_idx, next_seg_lines, max_skip, exact
            )
            if file_idx is None:
                ok = False
                break

            # Match the next segment
            file_idx = _match_segment(file_lines, file_idx, next_seg_lines)
            if file_idx is None:
                ok = False
                break

        if ok:
            candidates.append((start, file_idx))

    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if start_hint is not None:
        return min(candidates, key=lambda x: abs((x[0] + 1) - start_hint))
    print(f"Error: Ambiguous match. Found {len(candidates)} instances of block.")
    return None


def read_patch_text(path):
    """
    The text of a patch file, however the tool that saved it encoded it.

    A patch is UTF-8. On Windows it has often been through something with
    other ideas first: Notepad puts a byte-order mark in front, PowerShell
    5's `>` and Out-File write UTF-16, and older editors save in the ANSI
    code page. The first two announce themselves and are read as what they
    are. Anything else that is not UTF-8 is read in the locale's encoding,
    as every patch was before this function existed, and never refused: a
    stray byte in a comment should not stop the blocks around it.
    """
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode(locale.getpreferredencoding(False), errors="replace")
    return text.replace("\r\n", "\n")


def _strip_diff_prefix(raw_path):
    """
    Strip a git-style 'a/' or 'b/' prefix from a header path.

    An absolute target written as '--- a/usr/local/lib/x.py' loses its leading
    slash to this strip and silently becomes a relative path that resolves
    against the cwd. Git's own reading (repo-relative 'usr/local/lib/x.py')
    wins whenever such a file actually exists; otherwise fall back to reading
    it as the absolute path the leading slash was taken from.
    """
    stripped = raw_path[2:]
    if os.path.exists(stripped):
        return stripped
    if not os.path.isabs(stripped):
        absolute = os.sep + stripped
        if os.path.exists(absolute):
            return absolute
    return stripped


def parse_multi_file_patch(content, default_target=None):
    """Parses a patch file containing multiple file sections."""
    changes = {}
    current_file = default_target
    current_annotation = None
    lines = content.splitlines()
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Capture Annotations
        if stripped.startswith("@"):
            current_annotation = stripped[1:].strip()
            i += 1
            continue

        if (
            line.startswith("--- ")
            or line.startswith("+++ ")
            or line.startswith("File: ")
        ):
            parts = line.split(maxsplit=1)
            if len(parts) > 1:
                raw_path = parts[1].strip()
                if (line.startswith("--- ") and raw_path.startswith("a/")) or (
                    line.startswith("+++ ") and raw_path.startswith("b/")
                ):
                    raw_path = _strip_diff_prefix(raw_path)
                current_file = raw_path
            current_annotation = None  # Reset annotation on file change
            i += 1
            continue

        # ! DELETE FILE — whole-file deletion shorthand
        if stripped.upper() in ("! DELETE FILE", "!DELETE FILE", "! DELETE"):
            if current_file:
                if current_file not in changes:
                    changes[current_file] = []
                changes[current_file].append(
                    {
                        "patch_line": i + 1,
                        "hint": None,
                        "search": [],
                        "replace": [],
                        "tail": [],
                        "annotation": current_annotation or "Delete file",
                    }
                )
                current_annotation = None
            i += 1
            continue

        # ! CHMOD +x / ! CHOWN user:group — attribute changes, applied after
        # the file's content hunks. Kept in the same list as the blocks, with
        # an "op" key, so the path still shows up for --revert.
        attr_match = ATTR_DIRECTIVE_RE.match(stripped)
        if attr_match:
            if current_file:
                op = attr_match.group(1).lower()
                changes.setdefault(current_file, []).append(
                    {
                        "patch_line": i + 1,
                        "op": op,
                        "arg": attr_match.group(2),
                        "annotation": current_annotation,
                    }
                )
                current_annotation = None
            i += 1
            continue

        # ! REPLACE old => new — whole-word rename, applied after the file's
        # hunks. A line that starts like one but does not parse is kept, with
        # no `old`, so it is reported as a failure rather than dropped: a
        # rename that silently does nothing is worse than one that complains.
        replace_match = REPLACE_DIRECTIVE_RE.match(stripped)
        if replace_match:
            if current_file:
                parts = REPLACE_ARGS_RE.match(replace_match.group(1))
                changes.setdefault(current_file, []).append(
                    {
                        "patch_line": i + 1,
                        "op": "replace",
                        "old": parts.group(1) if parts else None,
                        "new": parts.group(2) if parts else None,
                        "raw": stripped,
                        "annotation": current_annotation,
                    }
                )
                current_annotation = None
            i += 1
            continue

        # ! SET path = value / ! DEL path / ! APPEND path = value — structured
        # edits, applied after the file's hunks. As with ! REPLACE, a line
        # that does not parse is kept, with no `path`, so it fails loudly.
        struct_match = STRUCT_DIRECTIVE_RE.match(stripped)
        if struct_match:
            if current_file:
                op = struct_match.group(1).lower()
                path, value = _split_struct_args(struct_match.group(2))
                if (value is None) != (op == "del"):
                    path = None
                changes.setdefault(current_file, []).append(
                    {
                        "patch_line": i + 1,
                        "op": op,
                        "path": path,
                        "value": value,
                        "raw": stripped,
                        "annotation": current_annotation,
                    }
                )
                current_annotation = None
            i += 1
            continue

        # Support ':' or '~' for range hints (e.g., 10:15 or 10~15)
        # ALLOW '<<' (2 brackets) as a start marker, but ONLY if the line ends immediately
        # after the hint. This prevents matching C++ streams or bitwise shifts like '<< 5;'.
        block_match = BLOCK_OPEN_RE.match(stripped)

        if block_match:
            block_start_line = i + 1

            if not current_file:
                i += 1
                continue

            hint_start = int(block_match.group(1)) if block_match.group(1) else None

            i += 1
            search_lines = []
            while i < len(lines) and lines[i].strip() != "====":
                search_lines.append(lines[i])
                i += 1

            if i < len(lines) and lines[i].strip() == "====":
                i += 1
                replace_lines = []
                tail_lines = []

                # Consume Replace Block (until >>>> OR second ====)
                while i < len(lines):
                    s = lines[i].strip()
                    if s == ">>>>" or s == "====":
                        break
                    replace_lines.append(lines[i])
                    i += 1

                # Check for Tail Context (second ====)
                if i < len(lines) and lines[i].strip() == "====":
                    i += 1  # skip second ====
                    while i < len(lines) and lines[i].strip() != ">>>>":
                        tail_lines.append(lines[i])
                        i += 1

                if i < len(lines) and lines[i].strip() == ">>>>":
                    if current_file not in changes:
                        changes[current_file] = []

                    changes[current_file].append(
                        {
                            "patch_line": block_start_line,
                            "hint": hint_start,
                            "search": search_lines,
                            "replace": replace_lines,
                            "tail": tail_lines,
                            "annotation": current_annotation,
                        }
                    )
                    current_annotation = None  # Consumed
            i += 1
            continue

        i += 1

    return changes


def _split_struct_args(rest):
    """
    Split the arguments of `! SET` / `! DEL` / `! APPEND` into (path, value).

    The path ends at the first `=` that is not inside quotes or brackets, so
    `.env["A=B"] = 1` and `//item[@id='x'] = y` both split where they should.
    value is None when there is no such `=`, and path is None when there is
    nothing in front of it.
    """
    quote = None
    depth = 0
    for at, char in enumerate(rest):
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        elif char == "=" and depth == 0:
            return rest[:at].strip() or None, rest[at + 1:].strip()
    return rest.strip() or None, None


def parse_requires(content):
    """
    The commits a patch says it builds on: every `! REQUIRES <commit>` line
    outside a search/replace block, in order, without duplicates.

    Kept apart from parse_multi_file_patch because a requirement belongs to
    the patch, not to one of its files. Lines inside a block are skipped: a
    patch to this project's own documentation may well contain the directive
    as text it is adding.
    """
    found = []
    in_block = False
    for line in content.splitlines():
        stripped = line.strip()
        if in_block:
            in_block = stripped != ">>>>"
            continue
        if BLOCK_OPEN_RE.match(stripped):
            in_block = True
            continue
        match = REQUIRES_DIRECTIVE_RE.match(stripped)
        if match and match.group(1) not in found:
            found.append(match.group(1))
    return found


def _current_umask():
    mask = os.umask(0)
    os.umask(mask)
    return mask


def apply_chmod_spec(spec, current_mode, is_dir=False, umask=None):
    """
    Return the permission bits `chmod <spec>` would leave on a file.

    Accepts octal (`755`, `0644`, `4755`) and chmod(1) symbolic clauses
    (`+x`, `u+x,g-w`, `a=r`, `go-rwx`, `u+X`). As with chmod(1), a clause
    with no who-letters is filtered through the umask. Raises ValueError on
    anything else.
    """
    if re.fullmatch(r"[0-7]{1,4}", spec):
        return int(spec, 8)

    mode = stat.S_IMODE(current_mode)
    who_masks = {"u": 0o4700, "g": 0o2070, "o": 0o1007, "a": 0o7777}
    for clause in spec.split(","):
        m = re.fullmatch(r"([ugoa]*)((?:[-+=][rwxXst]*)+)", clause)
        if not m:
            raise ValueError(f"invalid mode {spec!r}")
        who = m.group(1)
        who_mask = 0
        for w in who or "a":
            who_mask |= who_masks[w]
        filt = 0o7777
        if not who:
            filt &= ~(_current_umask() if umask is None else umask)
        for op, perms in re.findall(r"([-+=])([rwxXst]*)", m.group(2)):
            bits = 0
            for p in perms:
                if p == "r":
                    bits |= 0o444
                elif p == "w":
                    bits |= 0o222
                elif p == "x":
                    bits |= 0o111
                elif p == "X":
                    if is_dir or mode & 0o111:
                        bits |= 0o111
                elif p == "s":
                    bits |= stat.S_ISUID | stat.S_ISGID
                elif p == "t":
                    bits |= stat.S_ISVTX
            bits &= who_mask & filt
            if op == "+":
                mode |= bits
            elif op == "-":
                mode &= ~bits
            else:
                mode = (mode & ~who_mask) | bits
    return mode


def _resolve_id(name, kind):
    if name.isdigit():
        return int(name)
    db = pwd if kind == "user" else grp
    if db is None:
        raise ValueError(f"cannot look up {kind} names on this platform")
    try:
        entry = db.getpwnam(name) if kind == "user" else db.getgrnam(name)
    except KeyError:
        raise ValueError(f"unknown {kind} {name!r}") from None
    return entry.pw_uid if kind == "user" else entry.gr_gid


def parse_chown_spec(spec):
    """
    Parse `user`, `user:group` or `:group` (names or numeric ids).

    Returns (uid, gid) with -1 for "leave unchanged", as os.chown expects.
    """
    user, sep, group = spec.partition(":")
    if not user and not group:
        raise ValueError(f"invalid owner {spec!r}")
    uid = _resolve_id(user, "user") if user else -1
    gid = _resolve_id(group, "group") if group else -1
    return uid, gid


def format_mode(mode):
    """`0755 (rwxr-xr-x)` — octal plus ls-style letters."""
    mode = stat.S_IMODE(mode)
    return f"{mode:04o} ({stat.filemode(mode)[1:]})"


def format_owner(uid, gid):
    """`user:group`, falling back to numeric ids that have no name."""
    user, group = str(uid), str(gid)
    if pwd is not None:
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            pass
    if grp is not None:
        try:
            group = grp.getgrgid(gid).gr_name
        except KeyError:
            pass
    return f"{user}:{group}"


# Outcomes that mean a block did not do what the patch asked. Anything else
# is either APPLIED or a no-op (already applied, already absent, unchanged).
FAILURE_STATUSES = frozenset({"FAILED", "BLOCKED", "CONFLICT", "EMPTY_SEARCH"})


def _record(items, block, status, auto_label=None):
    """
    Append one block's outcome to a file's result list and return the entry.

    `label` is the patch author's `@` comment when there is one. Whole-file
    and attribute directives fall back to `auto_label`, a description
    xtrpatch made up ("Create file", "CHMOD +x"), flagged with `auto` so a
    caller can tell the two apart. `items` may be None: callers that do not
    want results pass nothing and get a throwaway entry back.
    """
    label = block.get("annotation") if block else None
    auto = False
    if not label or (auto_label and label == auto_label):
        label, auto = auto_label, True
    entry = {"label": label, "auto": auto, "status": status}
    if items is not None:
        items.append(entry)
    return entry


def result_failed(result):
    """True when any block of one file's result did not apply."""
    return any(i["status"] in FAILURE_STATUSES for i in result["items"])


def result_changed(result):
    """True when at least one block of one file's result was applied."""
    return any(i["status"] == "APPLIED" for i in result["items"])


def _is_attr_op(block):
    return block.get("op") in ("chmod", "chown")


def _is_replace_op(block):
    return block.get("op") == "replace"


def _is_struct_op(block):
    return block.get("op") in ("set", "del", "append")


def _op_label(op):
    """How a directive is named in reports when it has no `@` comment."""
    if _is_struct_op(op):
        if op["path"] is None:
            return op["raw"].lstrip("! ").strip()
        if op["op"] == "del":
            return f"DEL {op['path']}"
        return f"{op['op'].upper()} {op['path']} = {op['value']}"
    if _is_replace_op(op):
        if op["old"] is None:
            return op["raw"].lstrip("! ").strip()
        return f"REPLACE {op['old']} => {op['new']}"
    return f"{op['op'].upper()} {op['arg']}"


def _word_pattern(text):
    """
    A regex for `text` taken literally, as a whole word.

    The boundary is only demanded at an end that is itself a word character:
    `count` must not match inside `discount`, but `->` or `.old` have no word
    edge to respect on that side.
    """
    head = r"(?<!\w)" if re.match(r"\w", text[0]) else ""
    tail = r"(?!\w)" if re.match(r"\w", text[-1]) else ""
    return re.compile(head + re.escape(text) + tail)


def _apply_replace_ops(filepath, ops, output_fn, items=None):
    """
    Run `! REPLACE old => new` directives against an existing file, in order.

    Each is literal and whole-word. One that finds nothing is a failure,
    unless `new` is already there, which is what a re-run looks like. Returns
    True if any directive failed.
    """
    outcomes = [
        _record(items, op, "FAILED", auto_label=_op_label(op)) for op in ops
    ]
    try:
        # newline="" both ways: a rename has no business changing line endings.
        with open(filepath, "r", encoding="utf-8", newline="") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        for op in ops:
            output_fn(f"❌ {filepath} ... {_op_label(op)} FAILED: {e}")
        return True

    changed = False
    for op, outcome in zip(ops, outcomes):
        label = _op_label(op)
        old, new = op["old"], op["new"]
        if old is None:
            output_fn(
                f"❌ {filepath} ... {label} FAILED: expected `! REPLACE old => new`"
            )
            continue
        if old == new:
            output_fn(f"❌ {filepath} ... {label} FAILED: old and new are the same")
            continue
        text, count = _word_pattern(old).subn(lambda _m, new=new: new, text)
        if count:
            changed = True
            outcome["status"] = "APPLIED"
            places = "place" if count == 1 else "places"
            output_fn(f"🔁 {filepath} ... {label} ({count} {places})")
        elif _word_pattern(new).search(text):
            outcome["status"] = "SKIPPED"
            output_fn(f"🧠 {filepath} ... {label} [Already Applied]")
        else:
            output_fn(f"❌ {filepath} ... {label} FAILED: no whole-word match")

    if changed:
        try:
            with open(filepath, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        except OSError as e:
            for outcome in outcomes:
                if outcome["status"] == "APPLIED":
                    outcome["status"] = "FAILED"
            output_fn(f"❌ {filepath} ... FAILED TO WRITE: {e}")
        _save_state_checksum(filepath)
    return any(o["status"] == "FAILED" for o in outcomes)


_STRUCT_USAGE = {
    "set": "! SET path = value",
    "del": "! DEL path",
    "append": "! APPEND path = value",
}


def _apply_struct_ops(filepath, ops, output_fn, items=None):
    """
    Run `! SET` / `! DEL` / `! APPEND` directives against an existing JSON,
    XML or YAML file, in order.

    Each one stands alone: a directive that fails leaves the file as the ones
    before it left it, and the ones after it still run. One that asks for
    what the file already says is skipped, which is what a re-run looks
    like. Returns True if any directive failed.
    """
    # Imported here so a patch without these directives never loads the
    # JSON, XML and YAML readers. See structedit.py.
    from xtrshow import structedit

    outcomes = [
        _record(items, op, "FAILED", auto_label=_op_label(op)) for op in ops
    ]
    try:
        # Bytes, not text: the edit is a splice, and whatever line endings
        # and encoding the file has are not this directive's to change.
        with open(filepath, "rb") as f:
            data = f.read()
    except OSError as e:
        for op in ops:
            output_fn(f"❌ {filepath} ... {_op_label(op)} FAILED: {e}")
        return True

    changed = False
    for op, outcome in zip(ops, outcomes):
        label = _op_label(op)
        if op["path"] is None:
            output_fn(
                f"❌ {filepath} ... {label} FAILED: "
                f"expected `{_STRUCT_USAGE[op['op']]}`"
            )
            continue
        try:
            new = structedit.edit(filepath, data, op["op"], op["path"], op["value"])
        except structedit.EditError as e:
            output_fn(f"❌ {filepath} ... {label} FAILED: {e}")
            continue
        except Exception as e:  # A bug in the editor, not in the patch.
            # Nothing has been written, and `data` is still the last good
            # result, so say so and carry on with the rest of the patch.
            output_fn(
                f"❌ {filepath} ... {label} FAILED: internal error "
                f"({type(e).__name__}: {e}); nothing was changed"
            )
            continue
        if new is None:
            outcome["status"] = "SKIPPED"
            if op["op"] == "del":
                output_fn(f"⏭️  {filepath} ... {label} [Already Absent]")
            else:
                output_fn(f"🧠 {filepath} ... {label} [Already Applied]")
            continue
        data = new
        changed = True
        outcome["status"] = "APPLIED"
        output_fn(f"🧩 {filepath} ... {label}")

    if changed:
        try:
            with open(filepath, "wb") as f:
                f.write(data)
        except OSError as e:
            for outcome in outcomes:
                if outcome["status"] == "APPLIED":
                    outcome["status"] = "FAILED"
            output_fn(f"❌ {filepath} ... FAILED TO WRITE: {e}")
        _save_state_checksum(filepath)
    return any(o["status"] == "FAILED" for o in outcomes)


def _apply_attribute_ops(
    filepath, ops, output_fn, allow_special_modes=False, items=None
):
    """Run `! CHMOD` / `! CHOWN` directives against an existing file, in order."""
    for op in ops:
        label = _op_label(op)
        # Assume failure until a branch below says otherwise, so an early
        # `continue` cannot leave a refused directive looking successful.
        outcome = _record(items, op, "FAILED", auto_label=label)
        try:
            st = os.stat(filepath)
            if op["op"] == "chmod":
                old = stat.S_IMODE(st.st_mode)
                new = apply_chmod_spec(op["arg"], st.st_mode, stat.S_ISDIR(st.st_mode))
                if new & SPECIAL_MODE_BITS & ~old and not allow_special_modes:
                    output_fn(
                        f"❌ {filepath} ... {label} REFUSED "
                        "(sets setuid/setgid/sticky; rerun with --allow-special-modes)"
                    )
                    continue
                if new == old:
                    output_fn(f"⏭️  {filepath} ... MODE {format_mode(old)} (unchanged)")
                    outcome["status"] = "SKIPPED"
                    continue
                os.chmod(filepath, new)
                output_fn(
                    f"🔐 {filepath} ... MODE {format_mode(old)} → {format_mode(new)}"
                )
            else:
                if not hasattr(os, "chown"):
                    raise ValueError("chown is not supported on this platform")
                uid, gid = parse_chown_spec(op["arg"])
                old = format_owner(st.st_uid, st.st_gid)
                os.chown(filepath, uid, gid)
                st = os.stat(filepath)
                new = format_owner(st.st_uid, st.st_gid)
                output_fn(f"👤 {filepath} ... OWNER {old} → {new}")
            outcome["status"] = "APPLIED"
        except (ValueError, OSError) as e:
            output_fn(f"❌ {filepath} ... {label} FAILED: {e}")


def _attrs_sidecar(backup_path):
    return Path(str(backup_path) + ".attrs")


def _save_attrs(src, backup_path):
    """Record mode and owner next to a backup so --revert can restore them."""
    try:
        st = os.stat(src)
        _attrs_sidecar(backup_path).write_text(
            json.dumps(
                {"mode": f"{stat.S_IMODE(st.st_mode):04o}", "uid": st.st_uid, "gid": st.st_gid}
            ),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"  ! Warning: Failed to save file attributes: {e}")


def _restore_attrs(backup_path, target):
    """Put back the mode and owner recorded by _save_attrs, if any."""
    sidecar = _attrs_sidecar(backup_path)
    if not sidecar.exists():
        return
    try:
        attrs = json.loads(sidecar.read_text(encoding="utf-8"))
        os.chmod(target, int(attrs["mode"], 8))
        st = os.stat(target)
        if (st.st_uid, st.st_gid) != (attrs["uid"], attrs["gid"]) and hasattr(os, "chown"):
            try:
                os.chown(target, attrs["uid"], attrs["gid"])
            except OSError as e:
                print(
                    f"  ! Could not restore owner "
                    f"{format_owner(attrs['uid'], attrs['gid'])}: {e}"
                )
    except Exception as e:
        print(f"  ! Warning: Failed to restore file attributes: {e}")


def _compute_checksum(filepath):
    """Compute SHA256 checksum of a file."""
    import hashlib

    sha256 = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def _save_checksum(backup_path):
    """Write a .sha256 file next to a backup."""
    try:
        checksum = _compute_checksum(backup_path)
        Path(str(backup_path) + ".sha256").write_text(checksum, encoding="utf-8")
    except Exception as e:
        print(f"  ! Warning: Failed to save checksum: {e}")


def _newline_of(filepath):
    """
    The line ending to write a file back with: the one most of its lines
    have, or None (the platform's own) for a file with no line breaks yet.

    Hunks work on lines read with universal newlines, so every line ends in
    "\n" by the time it is written. Left to the platform, that write turned
    a CRLF file into LF on Linux and an LF file into CRLF on Windows: a
    one-line patch that changed every line of the file.
    """
    with open(filepath, "rb") as f:
        data = f.read()
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if not crlf and not lf:
        return None
    return "\r\n" if crlf > lf else "\n"


def _backup_rel_path(filepath):
    """
    Path of a target file *within* the backup tree.

    Files under the cwd mirror their relative path. Files outside it used to
    collapse to their bare basename, so two 'operations.py' from different
    trees shared one set of backups — and --revert could hand back the wrong
    file's contents. Mirror the full absolute path under _abs/ instead so
    distinct targets never share a slot.
    """
    src = absolute(filepath)
    try:
        return src.relative_to(Path.cwd())
    except ValueError:
        pass

    parts = []
    for part in src.parts:
        # Drops the root ('/' -> '') and sanitizes Windows drives ('C:\' -> 'C')
        cleaned = part.strip("/\\").replace(":", "")
        if cleaned:
            parts.append(cleaned)
    return Path(ABS_BACKUP_PREFIX).joinpath(*parts)


def _backup_location(filepath, backup_root=None):
    """Returns (directory inside .xtr/backup, filename) for a target file."""
    rel_path = _backup_rel_path(filepath)
    if backup_root is None:
        backup_root = default_backup_root()
    return backup_root / rel_path.parent, rel_path.name


def _state_checksum_path(filepath):
    """Path of the .last.sha256 file recording the post-patch state."""
    backup_dir, filename = _backup_location(filepath)
    return backup_dir / (filename + ".last.sha256")


def _save_state_checksum(filepath):
    """Record the checksum of the file as it exists NOW (post-patch)."""
    try:
        dest = _state_checksum_path(filepath)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(_compute_checksum(filepath), encoding="utf-8")
    except Exception as e:
        print(f"  ! Warning: Failed to save state checksum: {e}")


def _verify_checksum(filepath):
    """
    Check whether filepath still matches the post-patch state checksum
    saved after the last successful patch. Returns True if no state has
    been recorded yet (first patch) or if they match. Returns False and
    prints a warning if the file was edited externally in between.
    """
    try:
        state_path = _state_checksum_path(filepath)
        if not state_path.exists():
            return True  # No prior recorded state, nothing to verify

        expected = state_path.read_text(encoding="utf-8").strip()
        actual = _compute_checksum(filepath)
        if actual != expected:
            print(f"  ⚠️  {filepath} has been modified externally since last patch.")
            print(f"     Saved:   {expected[:12]}...")
            print(f"     Current: {actual[:12]}...")
            print(f"     Backup may not reflect the true original. Continuing anyway.")
            return False
    except Exception as e:
        print(f"  ! Warning: Checksum verification failed: {e}")
    return True


def get_backup_path(src_path, backup_dir_root):
    """Calculates the next available versioned path."""
    base_backup_dir, filename = _backup_location(src_path, backup_dir_root)
    base_backup_dir.mkdir(parents=True, exist_ok=True)

    v0 = base_backup_dir / (filename + ".orig")
    if not v0.exists():
        return v0, 0

    i = 1
    while True:
        next_path = base_backup_dir / (filename + f".{i}.orig")
        if not next_path.exists():
            return next_path, i
        i += 1


def create_backup(filepath):
    """Creates a versioned backup of the file."""
    try:
        src = absolute(filepath)
        dest, version = get_backup_path(src, default_backup_root())
        shutil.copy2(src, dest)
        _save_checksum(dest)
        _save_attrs(src, dest)
        return dest, version
    except Exception as e:
        print(f"  ! Warning: Failed to create backup: {e}")
        return None, None


def archive_patch_file(patch_source_path, target_filepath, version_index):
    """
    Copies the patch file to .xtr/backup/.../target_file.version.patch
    This stores the patch alongside the backup of the file it modified.
    """
    if not patch_source_path:
        return
    try:
        # Calculate where the backup lives
        backup_dir, filename = _backup_location(target_filepath)
        backup_dir.mkdir(parents=True, exist_ok=True)

        # Format: target.py.patch (v0), target.py.1.patch (v1)
        if version_index == 0:
            dest = backup_dir / (filename + ".patch")
        else:
            dest = backup_dir / (filename + f".{version_index}.patch")

        if not dest.exists():
            shutil.copy2(patch_source_path, dest)
            print(f"  (Patch archived to {dest})")

    except Exception as e:
        print(f"  ! Warning: Failed to archive patch file: {e}")


def save_log_file(log_content, target_filepath, version_index):
    """Saves the command output log."""
    try:
        backup_dir, filename = _backup_location(target_filepath)
        backup_dir.mkdir(parents=True, exist_ok=True)

        suffix = ".out" if version_index == 0 else f".{version_index}.out"
        dest = backup_dir / (filename + suffix)

        with open(dest, "w", encoding="utf-8") as f:
            f.write(log_content)
    except Exception as e:
        print(f"  ! Warning: Failed to save log file: {e}")


def save_error_report(target_filepath, version_index, log_content):
    """Creates a combined error report with quintuple backticks."""
    try:
        backup_dir, filename = _backup_location(target_filepath)

        suffix_base = "" if version_index == 0 else f".{version_index}"

        orig_path = backup_dir / (filename + suffix_base + ".orig")
        patch_path = backup_dir / (filename + suffix_base + ".patch")

        report_path = backup_dir / (filename + suffix_base + ".rpterr")

        report = []

        # 1. Original
        report.append(f"Content of {orig_path.name}:")
        report.append("'''''")
        if orig_path.exists():
            report.append(orig_path.read_text(encoding="utf-8"))
        else:
            report.append("(File not found)")
        report.append("'''''\n")

        # 2. Patch
        report.append(f"Content of {patch_path.name}:")
        report.append("'''''")
        if patch_path.exists():
            report.append(read_patch_text(patch_path))
        else:
            report.append("(File not found)")
        report.append("'''''\n")

        # 3. Output
        report.append(f"Output Log:")
        report.append("'''''")
        report.append(log_content)
        report.append("'''''\n")

        with open(report_path, "w", encoding="utf-8") as f:
            f.write("\n".join(report))

        print(f"  ! Error Report generated: {report_path}")

    except Exception as e:
        print(f"  ! Warning: Failed to generate error report: {e}")


def _reverted_labels(backup_dir, filename, version, target):
    """
    The `@` comments of the patch a backup was taken for, i.e. what restoring
    that backup undoes. Read from the patch archived beside the backup, so it
    describes the change actually being reverted rather than whichever patch
    file happens to be named on the command line. Best effort: no archive, or
    one that no longer parses, yields an empty list.
    """
    suffix = ".patch" if version == 0 else f".{version}.patch"
    archive = backup_dir / (filename + suffix)
    try:
        changes = parse_multi_file_patch(
            read_patch_text(archive), default_target=str(target)
        )
    except (OSError, UnicodeDecodeError):
        return []
    for path, blocks in changes.items():
        try:
            same = absolute(path) == target
        except OSError:
            same = False
        if same:
            return [b["annotation"] for b in blocks if b.get("annotation")]
    return []


def revert_file(target_file):
    """
    Reverts the file to its most recent backup.

    Returns a result in the shape apply_changes uses: the path plus one item
    per comment of the patch being undone, or a single FAILED item when
    there was nothing to restore.
    """
    result = {"path": target_file, "items": []}
    outcome = _record(result["items"], None, "FAILED")
    try:
        target = absolute(target_file)
        backup_dir, filename = _backup_location(target)

        if not backup_dir.exists():
            print(f"No backups found for {target_file}")
            return result

        backups = []
        base = backup_dir / (filename + ".orig")
        if base.exists():
            backups.append((0, base))

        for f in backup_dir.iterdir():
            if f.name.startswith(filename + ".") and f.name.endswith(".orig"):
                parts = f.name.split(".")
                if len(parts) >= 3 and parts[-2].isdigit():
                    idx = int(parts[-2])
                    backups.append((idx, f))

        if not backups:
            print(f"No backups found for {target_file}")
            return result

        backups.sort(key=lambda x: x[0], reverse=True)
        latest_version, latest_backup = backups[0]

        print(f"Reverting {target_file}...")
        print(f"  Source: {latest_backup} (v{latest_version})")

        shutil.copy2(latest_backup, target)
        # copy2 brings the backup's timestamp along, and the file was not
        # last changed back then: it was changed just now. Anything that
        # goes by timestamps has to see that. `make` otherwise takes the
        # restored source for older than what was built from the patched
        # one, and git, where it has only the size and a whole-second
        # timestamp to go by (Windows), can take the file for unchanged, so
        # a `--revert -gc` committed nothing.
        try:
            os.utime(target, None)
        except OSError:
            pass  # The contents are back, which is what was asked for.
        _restore_attrs(latest_backup, target)
        print("  ✓ File restored successfully.")

        labels = _reverted_labels(backup_dir, filename, latest_version, target)
        if labels:
            result["items"] = [
                {"label": label, "auto": False, "status": "APPLIED"}
                for label in labels
            ]
        else:
            outcome["status"] = "APPLIED"

    except Exception as e:
        print(f"Error during revert: {e}")
    return result


def _apply_file_deletion(
    filepath, patch_source_path, output_fn, log_buffer, block=None, items=None
):
    """Handle file deletion (empty search + empty replace)."""
    version = 0
    outcome = _record(items, block, "FAILED", auto_label="Delete file")
    try:
        backup_path, version = create_backup(filepath)
        if backup_path and patch_source_path:
            archive_patch_file(patch_source_path, filepath, version)

        orig_len = 0
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                orig_len = len(f.readlines())
        except Exception:
            pass

        os.remove(filepath)
        try:
            _state_checksum_path(filepath).unlink(missing_ok=True)
        except Exception:
            pass
        output_fn(f"🗑️  {filepath} ... DELETED (Δ-{orig_len} lines)")
        outcome["status"] = "APPLIED"
        save_log_file("\n".join(log_buffer), filepath, version)
    except Exception as e:
        output_fn(f"❌ {filepath} ... FAILED TO DELETE: {e}")
        save_log_file("\n".join(log_buffer), filepath, version)
    return version


def _is_whole_file_delete(block):
    """
    True for a whole-file delete: no search and nothing to put back.

    Covers `! DELETE FILE` and the legacy empty/empty block that doc/GEMINI.md
    still teaches. The hint is ignored here, matching the standalone deletion
    branch in apply_changes.
    """
    return not block["search"] and not block["replace"]


def _is_whole_file_create(block):
    """
    True for a create-file block: empty search with a body to write.

    A hint of 0 is the legacy spelling of "top of file" and means the same as
    no hint. Any later line is refused: you cannot insert at line 20 of a file
    the preceding hunk just deleted, so that pairing was not thought through.
    """
    return not block["search"] and bool(block["replace"]) and block["hint"] in (None, 0)


def _apply_file_creation(
    filepath, blocks, patch_source_path, output_fn, log_buffer, items=None
):
    """Handle file creation (empty search, non-empty replace)."""
    version = 0
    outcome = _record(items, blocks[0], "FAILED", auto_label="Create file")
    try:
        new_content = "".join([l + "\n" for l in blocks[0]["replace"]])
        new_len = len(blocks[0]["replace"])

        backup_path, version = get_backup_path(Path(filepath), default_backup_root())
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        backup_path.touch()

        if patch_source_path:
            archive_patch_file(patch_source_path, filepath, version)

        Path(filepath).parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(new_content)

        _save_state_checksum(filepath)
        output_fn(f"✨ {filepath} ... CREATED (Δ+{new_len} lines)")
        outcome["status"] = "APPLIED"
        save_log_file("\n".join(log_buffer), filepath, version)
    except Exception as e:
        output_fn(f"❌ {filepath} ... FAILED TO CREATE: {e}")
        save_log_file("\n".join(log_buffer), filepath, version)
    return version


def _apply_file_rewrite(
    filepath, blocks, patch_source_path, output_fn, log_buffer, items=None
):
    """
    Handle whole-file replacement: `! DELETE FILE` followed by a create block.

    Two documented primitives composed to say "replace this file wholesale".
    Only this order is honoured. A lone create block against an existing file
    stays an error, because that shape is also what a block that simply lost
    its search text looks like, and truncating a file to the replace body on
    that guess would be destructive. The explicit delete states the intent.
    """
    version = 0
    # One outcome for the pair: the create block carries the comment that
    # describes the new contents, the delete half is only the mechanism.
    outcome = _record(items, blocks[1], "FAILED", auto_label="Rewrite file")
    try:
        new_lines = blocks[1]["replace"]
        new_content = "".join([l + "\n" for l in new_lines])

        orig_len = 0
        newline = None
        if os.path.exists(filepath):
            _verify_checksum(filepath)
            newline = _newline_of(filepath)
            with open(filepath, "r", encoding="utf-8") as f:
                orig_len = len(f.readlines())
            backup_path, version = create_backup(filepath)
            if backup_path is None:
                version = 0
        else:
            # Nothing to delete, so this degrades to a plain creation. Still
            # reserve the empty backup slot so --revert has a rung to land on.
            backup_path, version = get_backup_path(
                Path(filepath), default_backup_root()
            )
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            backup_path.touch()

        if patch_source_path:
            archive_patch_file(patch_source_path, filepath, version)

        Path(filepath).parent.mkdir(parents=True, exist_ok=True)
        with open(filepath, "w", encoding="utf-8", newline=newline) as f:
            f.write(new_content)

        _save_state_checksum(filepath)

        delta = len(new_lines) - orig_len
        sign = "+" if delta >= 0 else ""
        output_fn(f"♻️  {filepath} ... REWRITTEN (Δ{sign}{delta} lines)")
        outcome["status"] = "APPLIED"
        save_log_file("\n".join(log_buffer), filepath, version)
    except Exception as e:
        output_fn(f"❌ {filepath} ... FAILED TO REWRITE: {e}")
        save_log_file("\n".join(log_buffer), filepath, version)
    return version


def _detect_conflicts(blocks, file_lines):
    """
    Pre-flight pass: resolve all block positions and check for overlapping ranges.
    Returns a set of block indices (1-based) that conflict with an earlier block.
    """
    resolved = []  # list of (1-based index, start, end)
    conflicts = set()

    for i, block in enumerate(blocks, 1):
        if not block["search"] and block["hint"] is not None:
            idx = max(0, block["hint"] - 1)
            match = (idx, idx)
        else:
            match = find_match(file_lines, block["search"], block["hint"])

        if match:
            start, end = match
            for prev_i, prev_start, prev_end in resolved:
                if start < prev_end and end > prev_start:
                    print(
                        f"  ⚠️  Conflict: Block {i} (lines {start + 1}-{end}) overlaps "
                        f"Block {prev_i} (lines {prev_start + 1}-{prev_end}). Block {i} will be skipped."
                    )
                    conflicts.add(i)
                    break
            else:
                resolved.append((i, start, end))

    return conflicts


def _process_hunks(file_lines, blocks):
    """Match and apply all hunks to file_lines in place. Returns (error_occurred, file_delta_total, hunk_stats)."""
    conflicts = _detect_conflicts(blocks, file_lines)

    error_occurred = False
    file_delta_total = 0
    hunk_stats = []

    for i, block in enumerate(blocks, 1):
        hunk_res = {"id": i, "annotation": block.get("annotation", "")}

        if i in conflicts:
            error_occurred = True
            hunk_res["status"] = "CONFLICT"
            hunk_stats.append(hunk_res)
            continue

        if not block["search"] and block["hint"] is not None:
            idx = max(0, block["hint"] - 1)
            match = (idx, idx)
        else:
            match = find_match(file_lines, block["search"], block["hint"])

        if match:
            start, end = match
            valid_match = True

            if block.get("tail"):
                norm_tail_block = [normalize(l) for l in block["tail"] if normalize(l)]
                if norm_tail_block:
                    current_file_idx = end
                    tail_idx = 0
                    while tail_idx < len(norm_tail_block):
                        if current_file_idx >= len(file_lines):
                            valid_match = False
                            break
                        norm_file = normalize(file_lines[current_file_idx])
                        if not norm_file:
                            current_file_idx += 1
                            continue
                        if norm_file != norm_tail_block[tail_idx]:
                            valid_match = False
                            break
                        current_file_idx += 1
                        tail_idx += 1

            if valid_match:
                new_lines = [l + "\n" for l in block["replace"]]
                file_lines[start:end] = new_lines

                rep_len = len(block["search"])
                new_len = len(block["replace"])
                delta = new_len - rep_len
                file_delta_total += delta

                hunk_res.update(
                    {
                        "status": "APPLIED",
                        "rep": rep_len,
                        "new": new_len,
                        "delta": delta,
                    }
                )
            else:
                error_occurred = True
                hunk_res["status"] = "BLOCKED"
        else:
            already_applied = find_match(file_lines, block["replace"])
            if already_applied:
                hunk_res["status"] = "SKIPPED"
            elif not block["search"] and block["hint"] is None:
                # No search text was ever supplied, so reporting "Block Not
                # Found" would describe a search that never ran. This is a
                # whole-file directive that landed on a path already on disk.
                error_occurred = True
                hunk_res["status"] = "EMPTY_SEARCH"
                hunk_res["detail"] = (
                    "Stray Delete Directive"
                    if not block["replace"]
                    else "Cannot Create, File Exists"
                )
            else:
                error_occurred = True
                hunk_res["status"] = "FAILED"
                hunk_res["hint"] = block["hint"]

        hunk_stats.append(hunk_res)

    return error_occurred, file_delta_total, hunk_stats


def _print_hunk_report(hunk_stats, file_delta_total, filepath, output_fn):
    """Print the per-file patch report."""
    successes = [h for h in hunk_stats if h["status"] == "APPLIED"]
    fails = [
        h for h in hunk_stats if h["status"] in ("FAILED", "BLOCKED", "EMPTY_SEARCH")
    ]

    if not fails and successes:
        file_icon = "✅ SUCCESS"
    elif not fails and not successes:
        file_icon = "⏭️  SKIPPED"
    elif fails and successes:
        file_icon = "⚠️  PARTIAL"
    else:
        file_icon = "❌ FAILED"

    sign = "+" if file_delta_total >= 0 else ""
    output_fn(f"📄 {filepath:<40} {file_icon} (Δ{sign}{file_delta_total} lines)")

    for h in hunk_stats:
        desc = f"@ {h['annotation']}" if h["annotation"] else f"Hunk {h['id']}"
        if len(desc) > 30:
            desc = desc[:27] + "..."

        if h["status"] == "APPLIED":
            d_sign = "+" if h["delta"] >= 0 else ""
            meta = f"[Rep: {h['rep']}, New: {h['new']}, Δ{d_sign}{h['delta']}]"
            line = f"   {h['id']}. ✅ {desc:<32} {meta}"
        elif h["status"] == "SKIPPED":
            line = f"   {h['id']}. 🧠 {desc:<32} [Already Applied]"
        elif h["status"] == "BLOCKED":
            line = f"   {h['id']}. 🛑 {desc:<32} [Tail Context Mismatch]"
        elif h["status"] == "CONFLICT":
            line = f"   {h['id']}. ⚡ {desc:<32} [Overlaps Earlier Block]"
        elif h["status"] == "EMPTY_SEARCH":
            line = f"   {h['id']}. ❌ {desc:<32} [{h['detail']}]"
        elif h["status"] == "FAILED":
            hint = f"~Line {h['hint']}" if h.get("hint") else "No Hint"
            line = f"   {h['id']}. ❌ {desc:<32} [Block Not Found] {hint}"

        output_fn(line)


def apply_changes(
    changes_dict, patch_source_path=None, allow_special_modes=False, record_history=True
):
    """
    Applies parsed changes to files.

    Returns one result per file, in patch order: `{"path", "items"}`, where
    each item is a block's `{"label", "auto", "status"}`. See _record,
    result_failed and result_changed.

    The run is appended to .xtr/history (see _record_apply), so a bare
    `xtrpatch --revert` can undo exactly what it changed.
    """
    results = []
    # What each target held before the run, and which backup each one got,
    # for .xtr/history. Taken up front so the record describes the files as
    # this run found them, whatever happens part way through.
    before = {filepath: _hash_or_none(filepath) for filepath in changes_dict}
    versions = {}
    try:
        _apply_each(
            changes_dict, patch_source_path, allow_special_modes, results, versions
        )
    finally:
        if record_history:
            _record_apply(patch_source_path, results, before, versions)
    return results


def _apply_each(changes_dict, patch_source_path, allow_special_modes, results, versions):
    """The body of apply_changes: one file at a time, results appended as it goes."""
    for filepath, blocks in changes_dict.items():
        log_buffer = []
        items = []
        results.append({"path": filepath, "items": items})

        def output(msg):
            print(msg)
            log_buffer.append(str(msg))

        content_blocks = [b for b in blocks if "op" not in b]
        struct_ops = [b for b in blocks if _is_struct_op(b)]
        replace_ops = [b for b in blocks if _is_replace_op(b)]
        attr_ops = [b for b in blocks if _is_attr_op(b)]
        content_ops = struct_ops + replace_ops

        version = None
        if content_blocks:
            version = _apply_content_changes(
                filepath, content_blocks, patch_source_path, output, log_buffer, items
            )
        versions[filepath] = version

        # Directives run after the file's hunks: structured edits, then
        # renames, then attributes.
        if not content_ops and not attr_ops:
            continue

        if not os.path.exists(filepath):
            for op in content_ops + attr_ops:
                label = _op_label(op)
                _record(items, op, "FAILED", auto_label=label)
                output(f"❌ {filepath} ... {label} FAILED: file does not exist")
        else:
            if version is None:
                # Directive-only change: back up first so --revert can put the
                # old contents, mode and owner back.
                if content_ops:
                    _verify_checksum(filepath)
                backup_path, version = create_backup(filepath)
                if backup_path and patch_source_path:
                    archive_patch_file(patch_source_path, filepath, version)
                elif not backup_path:
                    version = 0
                versions[filepath] = version
            failed = bool(struct_ops) and _apply_struct_ops(
                filepath, struct_ops, output, items
            )
            if replace_ops and _apply_replace_ops(
                filepath, replace_ops, output, items
            ):
                failed = True
            if failed:
                save_error_report(filepath, version, "\n".join(log_buffer))
            _apply_attribute_ops(
                filepath, attr_ops, output, allow_special_modes, items
            )
        save_log_file("\n".join(log_buffer), filepath, version or 0)


def _apply_content_changes(
    filepath, blocks, patch_source_path, output, log_buffer, items=None
):
    """
    Apply one file's search/replace blocks.

    Returns the backup version written, or None when nothing was backed up.
    Each block's outcome is appended to `items` when a list is passed.
    """
    # --- File Rewrite ---
    # `! DELETE FILE` plus a create block on one path. Both hunks land in
    # the same list, so without this they would fall through to the
    # modification path and fail as two searchless searches.
    if (
        len(blocks) == 2
        and _is_whole_file_delete(blocks[0])
        and _is_whole_file_create(blocks[1])
    ):
        return _apply_file_rewrite(
            filepath, blocks, patch_source_path, output, log_buffer, items
        )

    # --- File Deletion ---
    if os.path.exists(filepath):
        if (
            len(blocks) == 1
            and not blocks[0]["search"]
            and not blocks[0]["replace"]
        ):
            return _apply_file_deletion(
                filepath, patch_source_path, output, log_buffer, blocks[0], items
            )

    # --- File Creation ---
    if not os.path.exists(filepath):
        if (
            len(blocks) == 1
            and not blocks[0]["search"]
            and not blocks[0]["replace"]
        ):
            output(f"⏭️  {filepath} ... ALREADY ABSENT (nothing to delete)")
            _record(items, blocks[0], "SKIPPED", auto_label="Delete file")
            return None
        if len(blocks) == 1 and not blocks[0]["search"]:
            return _apply_file_creation(
                filepath, blocks, patch_source_path, output, log_buffer, items
            )
        else:
            output(f"❌ {filepath} ... NOT FOUND (Cannot modify missing file)")
            for block in blocks:
                _record(items, block, "FAILED")
            return None

    # --- Modification ---
    _verify_checksum(filepath)
    backup_path, version = create_backup(filepath)
    if backup_path and patch_source_path:
        archive_patch_file(patch_source_path, filepath, version)
    elif not backup_path:
        version = 0

    try:
        newline = _newline_of(filepath)
        with open(filepath, "r", encoding="utf-8") as f:
            file_lines = f.readlines()
    except Exception as e:
        output(f"❌ {filepath} ... ERROR READING: {e}")
        for block in blocks:
            _record(items, block, "FAILED")
        return version

    error_occurred, file_delta_total, hunk_stats = _process_hunks(
        file_lines, blocks
    )

    _print_hunk_report(hunk_stats, file_delta_total, filepath, output)
    for block, stat_ in zip(blocks, hunk_stats):
        _record(items, block, stat_["status"])

    save_log_file("\n".join(log_buffer), filepath, version)

    error_occurred = any(h["status"] in FAILURE_STATUSES for h in hunk_stats)
    if error_occurred:
        save_error_report(filepath, version, "\n".join(log_buffer))

    successes = [h for h in hunk_stats if h["status"] == "APPLIED"]
    if successes:
        with open(filepath, "w", encoding="utf-8", newline=newline) as f:
            f.writelines(file_lines)
    _save_state_checksum(filepath)
    return version


# --- History ---------------------------------------------------------------
#
# .xtr/history is a JSON Lines log, one object per apply or revert, appended
# and never rewritten. A bare `xtrpatch --revert` reads it to undo the last
# apply exactly: the files that run changed and no others, each put back from
# the backup that run took, and only while each file still holds what that
# run left in it. Going by the log rather than by a file name means it does
# not matter which patch file the patch was pasted into, and a run that
# failed part way records what it did change, not what it meant to.
#
#   {"format": 1, "id": 7, "time": "2026-12-03T20:10:04Z", "action": "apply",
#    "patch": "scratch.patch", "patch_sha256": "…",
#    "files": [{"path": "src/a.py", "before": "<sha256>", "after": "<sha256>",
#               "backup": ".xtr/backup/src/a.py.3.orig",
#               "items": [{"label": "Add timeout", "auto": false,
#                          "status": "APPLIED"}, …]}, …]}
#
# A revert adds {"action": "revert", "reverts": 7, "complete": true, …} with
# the same per-file fields; "reverts" is null for `--revert <file>`. "before"
# and "after" are null for a file that did not exist. Paths are relative to
# the directory .xtr/ sits in, '/'-separated, or absolute for a target
# outside it.

HISTORY_FORMAT = 1


def _hash_or_none(path):
    """SHA-256 of a file, or None when there is no file there."""
    try:
        return _compute_checksum(path)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None
    except PermissionError:
        if os.path.isdir(path):
            return None  # Windows says "denied" for opening a directory.
        raise


def _history_name(path):
    """How a path is written in the history. See the comment above."""
    full = absolute(path)
    try:
        return full.relative_to(Path.cwd()).as_posix()
    except ValueError:
        return str(full)


def _backup_file(filepath, version):
    """The .orig a given backup version of `filepath` lives at."""
    backup_dir, filename = _backup_location(filepath)
    suffix = ".orig" if version == 0 else f".{version}.orig"
    return backup_dir / (filename + suffix)


def read_history():
    """
    Every entry in .xtr/history, oldest first. A line that does not parse
    (a run killed mid-write, a hand edit) is skipped with a warning rather
    than taking the whole log down with it.
    """
    try:
        text = history_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    entries = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            entry = None
        if isinstance(entry, dict) and isinstance(entry.get("id"), int):
            entries.append(entry)
        else:
            print(f"  ! Warning: skipping unreadable line {number} of {history_path()}")
    return entries


def _append_history(entry):
    """Add one entry to .xtr/history and return its id."""
    from datetime import datetime, timezone

    path = history_path()
    entry_id = max((e["id"] for e in read_history()), default=0) + 1
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = json.dumps(
        dict({"format": HISTORY_FORMAT, "id": entry_id, "time": stamp}, **entry),
        ensure_ascii=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    # A run killed mid-write can leave a last line with no newline. Start a
    # fresh one rather than gluing this entry onto it.
    lead = ""
    try:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                lead = "\n"
    except (FileNotFoundError, OSError):
        pass
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(lead + line + "\n")
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    return entry_id


def _file_record(path, before, after, backup, items):
    if backup is not None:
        try:
            backup = Path(backup).relative_to(Path.cwd()).as_posix()
        except ValueError:
            backup = str(backup)
    return {
        "path": _history_name(path),
        "before": before,
        "after": after,
        "backup": backup,
        "items": [
            {"label": i.get("label"), "auto": i.get("auto", False), "status": i["status"]}
            for i in items
        ],
    }


def _record_apply(patch_source_path, results, before, versions):
    """Append what an apply_changes run did to .xtr/history."""
    try:
        files = []
        for result in results:
            path = result["path"]
            version = versions.get(path)
            backup = None if version is None else _backup_file(path, version)
            files.append(
                _file_record(
                    path, before.get(path), _hash_or_none(path), backup, result["items"]
                )
            )
        entry = {"action": "apply", "patch": None, "patch_sha256": None}
        if patch_source_path:
            entry["patch"] = _history_name(patch_source_path)
            entry["patch_sha256"] = _hash_or_none(patch_source_path)
        entry["files"] = files
        _append_history(entry)
    except Exception as e:
        print(f"  ! Warning: Failed to record history: {e}")


def _record_revert(reverts, files, complete=True):
    try:
        _append_history(
            {"action": "revert", "reverts": reverts, "complete": complete, "files": files}
        )
    except Exception as e:
        print(f"  ! Warning: Failed to record history: {e}")


def _changed_by(record):
    """True when an apply changed this file: its contents, or its mode/owner."""
    return record.get("before") != record.get("after") or any(
        i.get("status") == "APPLIED" for i in record.get("items", [])
    )


def _local_time(when):
    """A history timestamp (UTC) as `2026-12-03 15:10` in local time."""
    from datetime import datetime, timezone

    try:
        stamp = datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return str(when)
    return stamp.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")


def _describe(entry):
    """`#7, scratch.patch, 2026-12-03 15:10` in local time."""
    patch = entry.get("patch") or "no patch file"
    return f"#{entry['id']}, {patch}, {_local_time(entry.get('time'))}"


def _last_undoable(entries):
    """
    The most recent apply that changed something and has not been reverted
    in full, with the file records it changed. (None, []) when there is none.
    Applies that changed nothing are passed over, and said so.
    """
    done = {
        e.get("reverts")
        for e in entries
        if e.get("action") == "revert" and e.get("complete", True)
    }
    for entry in reversed(entries):
        if entry.get("action") != "apply" or entry["id"] in done:
            continue
        files = [f for f in entry.get("files", []) if _changed_by(f)]
        if files:
            return entry, files
        print(f"  (Passing over {_describe(entry)}: it changed nothing.)")
    return None, []


def _short(digest):
    return "no file" if digest is None else digest[:12] + "…"


def _check_revertible(entry, files):
    """
    Why the files of `entry` cannot be put back, as a list of lines. Empty
    when every file holds what that apply left in it (or already holds what
    it found), and every backup needed is there and unchanged.
    """
    problems = []
    for record in files:
        path = record["path"]
        current = _hash_or_none(path)
        if current == record["after"]:
            pass
        elif current == record["before"]:
            continue  # Already as it was before the apply.
        elif current is None:
            problems.append(f"{path} was deleted after #{entry['id']} changed it.")
            continue
        elif record["after"] is None:
            problems.append(f"{path} was created again after #{entry['id']} deleted it.")
            continue
        else:
            problems.append(
                f"{path} has changed since #{entry['id']} was applied "
                f"(expected {_short(record['after'])}, found {_short(current)})."
            )
            continue
        if record["before"] is None:
            continue  # Created by the apply: reverting deletes it.
        backup = record.get("backup")
        if not backup:
            problems.append(f"{path}: no backup was recorded for it.")
        elif _hash_or_none(backup) != record["before"]:
            what = "is missing" if not os.path.exists(backup) else "does not match"
            problems.append(f"{path}: its backup {backup} {what}.")
    return problems


def _restore_record(record):
    """Put one file back as the apply found it. Returns True on success."""
    path = record["path"]
    current = _hash_or_none(path)
    if current == record["before"] and current != record["after"]:
        print(f"  ⏭️  {path} is already as it was.")
        return True
    try:
        if record["before"] is None:
            os.remove(path)
            try:
                _state_checksum_path(path).unlink(missing_ok=True)
            except OSError:
                pass
            print(f"  🗑️  {path} ... removed (the patch created it)")
            return True
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(record["backup"], path)
        # See revert_file: the restore happened now, not when the backup
        # was taken, and git on Windows needs to see that.
        try:
            os.utime(path, None)
        except OSError:
            pass
        _restore_attrs(record["backup"], path)
        _save_state_checksum(path)
        print(f"  ✓ {path} ... restored from {record['backup']}")
        return True
    except OSError as e:
        print(f"  ❌ {path} ... could not be restored: {e}")
        return False


def revert_last(plan=None):
    """
    Undo the most recent apply in .xtr/history that is not undone yet.

    Returns results in apply_changes' shape, or None when nothing was
    reverted (no history, or a file has changed since; the reason is
    printed). `plan` is the (entry, files) _plan_revert returned, checked
    again here because --git-commit may have stashed files in between.
    """
    entry, files = plan if plan else _plan_revert()
    if entry is None:
        return None
    problems = _check_revertible(entry, files)
    if problems:
        _print_refusal(entry, problems)
        return [
            {"path": f["path"], "items": [{"label": None, "auto": True, "status": "FAILED"}]}
            for f in files
        ]

    count = len(files)
    print(f"Reverting {_describe(entry)} ({count} file{'s' if count != 1 else ''})")
    results, records, complete = [], [], True
    for record in files:
        before = _hash_or_none(record["path"])
        ok = _restore_record(record)
        complete = complete and ok
        applied = [i for i in record.get("items", []) if i.get("status") == "APPLIED"]
        status = "APPLIED" if ok else "FAILED"
        items = [
            {"label": i.get("label"), "auto": i.get("auto", False), "status": status}
            for i in applied
        ] or [{"label": None, "auto": True, "status": status}]
        results.append({"path": record["path"], "items": items})
        records.append(
            _file_record(
                record["path"], before, _hash_or_none(record["path"]),
                record.get("backup"), items,
            )
        )
    _record_revert(entry["id"], records, complete)
    return results


def _plan_revert():
    """(entry, files) for a bare --revert, printing why when there is none."""
    entries = read_history()
    if not entries:
        print(f"Nothing to revert: there is no history in {XTR_DIRNAME}/history yet.")
        print("To restore a file from its latest backup: xtrpatch --revert <file>")
        return None, []
    entry, files = _last_undoable(entries)
    if entry is None:
        print("Nothing to revert: every apply in the history is already undone.")
    return entry, files


def _print_refusal(entry, problems):
    print(f"Not reverting {_describe(entry)}. Nothing was changed:")
    for problem in problems:
        print(f"  ⚠️  {problem}")
    print(
        "Reverting would throw away those changes. Undo them first, or restore "
        "a file from its latest backup with: xtrpatch --revert <file>"
    )


def print_history(limit=10):
    """`xtrpatch --history`: the last few entries, newest last."""
    entries = read_history()
    if not entries:
        print(f"No history in {XTR_DIRNAME}/history yet.")
        return
    undone = {e.get("reverts") for e in entries if e.get("action") == "revert"}
    for entry in entries[-limit:]:
        files = entry.get("files", [])
        if entry.get("action") == "apply":
            changed = [f for f in files if _changed_by(f)]
            failed = sum(
                1 for f in files for i in f.get("items", []) if i.get("status") in FAILURE_STATUSES
            )
            tag = "  (reverted)" if entry["id"] in undone else ""
            note = f", {failed} failed" if failed else ""
            print(f"{_describe(entry)}: applied, {len(changed)} file(s) changed{note}{tag}")
        else:
            target = f"#{entry['reverts']}" if entry.get("reverts") else "by file"
            print(f"#{entry['id']}, {_local_time(entry.get('time'))}: revert {target}")
        for f in files:
            mark = "*" if _changed_by(f) else " "
            print(f"    {mark} {f['path']}")


def _revert_files(targets):
    """`--revert <file>`: revert_file for each, recorded in the history."""
    results, records = [], []
    for target in targets:
        before = _hash_or_none(target)
        result = revert_file(target)
        results.append(result)
        records.append(
            _file_record(target, before, _hash_or_none(target), None, result["items"])
        )
    _record_revert(None, records, all(not result_failed(r) for r in results))
    return results


def _revert_targets(candidate):
    """
    What `--revert <candidate>` should restore: every file a patch names when
    the candidate is a patch file, otherwise the candidate itself.
    """
    if os.path.exists(candidate) and os.path.isfile(candidate):
        content = read_patch_text(candidate)
        if "--- a/" in content or "File: " in content:
            changes = parse_multi_file_patch(content)
            if changes:
                print(f"Found {len(changes)} target(s) in patch file to revert.")
                return list(changes.keys())
    return [candidate]


def _requirements_met(requires, ignore):
    """
    Check the patch's `! REQUIRES <commit>` lines before anything is written.
    Returns False when the run should stop.

    Independent of --git-commit: the point is to not apply a patch on top of
    a checkout that is missing the work it builds on, committing or not.
    """
    if not requires:
        return True
    if ignore:
        print(f"Skipping the commit check ({', '.join(requires)}): --ignore-requires.")
        return True

    from xtrshow import gitcommit

    problems = gitcommit.check_requires(requires)
    if not problems:
        return True
    for problem in problems:
        print(problem)
    if gitcommit.is_interactive():
        return gitcommit.confirm("Apply anyway?")
    print("Pass --ignore-requires to apply anyway.")
    return False


def _run(args, paths, action, revert=False):
    """
    Run `action` and return the exit code. With --git-commit the run is
    handed to gitcommit, which checks the repository first and commits
    after. Without it git is never consulted and the code stays 0, as it
    was before the flag existed.
    """
    if not args.git_commit:
        action()
        return 0

    # Imported here so plain xtrpatch never loads it. See gitcommit.py.
    from xtrshow.gitcommit import GitCommit, GitError

    session = GitCommit(
        prefix=args.git_msg_prefix,
        allow_dirty=args.git_allow_dirty,
        on_error=args.git_on_error,
    )
    try:
        return session.run(paths, action, revert=revert)
    except GitError as e:
        verb = "reverted" if revert else "applied"
        print(f"Error: {e}")
        print(f"Nothing was {verb}.")
        return 1


def main():
    use_utf8_output()
    parser = argparse.ArgumentParser(
        description="Apply AI-generated search/replace blocks",
        usage="%(prog)s [options] [target_file] [patch_file]",
    )
    parser.add_argument(
        "-v", "--version", action="version", version=f"%(prog)s {get_version()}"
    )

    parser.add_argument(
        "--revert",
        action="store_true",
        help="Undo the last apply (from .xtr/history); with a file or patch, "
        "restore those files from their latest backups instead",
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="List the recent applies and reverts in .xtr/history",
    )
    parser.add_argument(
        "--allow-special-modes",
        action="store_true",
        help="Let ! CHMOD set setuid, setgid or the sticky bit",
    )
    git_group = parser.add_argument_group(
        "git", "Commit what the patch (or --revert) changed, and check what it builds on."
    )
    git_group.add_argument(
        "-gc",
        "--git-commit",
        action="store_true",
        help="Commit the changed files on the current branch",
    )
    git_group.add_argument(
        "-gmp",
        "--git-msg-prefix",
        metavar="PREFIX",
        help='Start of the commit subject (default: "[xtrpatch] ")',
    )
    git_group.add_argument(
        "--git-allow-dirty",
        action="store_true",
        help="Commit target files whole even if they already had uncommitted "
        "changes, instead of asking to stash them",
    )
    git_group.add_argument(
        "--ignore-requires",
        action="store_true",
        help="Apply even if a `! REQUIRES <commit>` line in the patch is not met",
    )
    git_group.add_argument(
        "--git-on-error",
        choices=("ask", "commit", "skip"),
        help="Whether to still commit when some changes failed (default: ask; "
        "skip when there is no terminal)",
    )
    parser.add_argument(
        "args", nargs="*", help="Patch file to apply, or file to revert"
    )

    args = parser.parse_args()

    if not args.git_commit:
        for flag, given in (
            ("-gmp/--git-msg-prefix", args.git_msg_prefix is not None),
            ("--git-allow-dirty", args.git_allow_dirty),
            ("--git-on-error", args.git_on_error is not None),
        ):
            if given:
                parser.error(f"{flag} needs -gc/--git-commit")

    if not args.args and not args.revert and not args.history:
        parser.print_help()
        sys.exit(1)

    for src_path, dest_path in migrate_legacy_state():
        print(f"  ↪ Moved {src_path.name} into {XTR_DIRNAME}/{dest_path.name}")

    if args.history:
        print_history()
        sys.exit(0)

    if args.revert and not args.args:
        # Bare --revert: undo the last apply, going by .xtr/history. Checked
        # here first so a refusal never stashes anything under -gc; checked
        # again inside, after any stash, before a file is written.
        plan = _plan_revert()
        entry, files = plan
        if entry is None:
            sys.exit(1)
        problems = _check_revertible(entry, files)
        if problems:
            _print_refusal(entry, problems)
            sys.exit(1)
        seen = {f["path"]: _hash_or_none(f["path"]) for f in files}

        def action():
            # Under -gc, git may have stashed a target in between. Then the
            # file on disk is the committed one, the apply being undone was
            # never committed, and the stash pop would put it straight back.
            moved = [p for p, h in seen.items() if _hash_or_none(p) != h]
            if moved:
                print(
                    f"Not reverting #{entry['id']}: stashing changed "
                    f"{', '.join(moved)}, so that apply was never committed. "
                    "Revert it without -gc, or commit it first."
                )
                return [
                    {"path": p, "items": [{"label": None, "auto": True, "status": "FAILED"}]}
                    for p in moved
                ]
            return revert_last(plan) or []

        sys.exit(_run(args, list(seen), action, revert=True))

    if args.revert:
        targets = _revert_targets(args.args[0])
        sys.exit(
            _run(
                args,
                targets,
                lambda: _revert_files(targets),
                revert=True,
            )
        )

    patch_path = None
    target_override = None

    if len(args.args) == 1:
        patch_path = args.args[0]
    elif len(args.args) == 2:
        target_override = args.args[0]
        patch_path = args.args[1]
    else:
        print("Error: Expected [target_file] patch_file (at most 2 arguments).")
        sys.exit(1)

    if not os.path.exists(patch_path):
        print(f"Error: File '{patch_path}' not found.")
        sys.exit(1)

    content = read_patch_text(patch_path)

    changes = parse_multi_file_patch(content, default_target=target_override)

    if not changes:
        print("No valid blocks found in patch file.")
        sys.exit(1)

    if not _requirements_met(parse_requires(content), args.ignore_requires):
        print("Nothing was applied.")
        sys.exit(1)

    sys.exit(
        _run(
            args,
            list(changes.keys()),
            lambda: apply_changes(
                changes,
                patch_source_path=patch_path,
                allow_special_modes=args.allow_special_modes,
            ),
        )
    )


if __name__ == "__main__":
    main()

# Copyright Michael Godfrey 2026 | aloecraft.org <michael@aloecraft.org>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
