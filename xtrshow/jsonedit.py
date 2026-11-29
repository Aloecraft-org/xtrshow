#!/usr/bin/env python3

# ./xtrshow/jsonedit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
Set, delete and append values in a JSON document without reformatting it.

json.loads followed by json.dumps would be twenty lines and would rewrite
the whole file: indentation, inline arrays, number spellings. A patch tool
that turns a one-value change into a whole-file diff has failed at its one
job. So this module records where every value sits in the text and splices
only the span that changes. Every byte outside the edit stays as it was.

It also reads JSON with comments (`//`, `/* */`) and trailing commas, because
tsconfig.json and .vscode/settings.json are written that way and the standard
library's reader refuses them outright.

Paths follow jq: `.name`, `.a.b`, `.items[0]`, `.items[-1]`, `.["odd key"]`,
and `.` for the whole document.
"""
import json
import re

from xtrshow.structedit import EditError

_WS = " \t\r\n"
_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_STRING_RE = re.compile(
    r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"'
)
# NaN and the infinities are not JSON, but json.dumps writes them and
# json.loads reads them, so files containing them exist.
_LITERALS = ("true", "false", "null", "NaN", "Infinity", "-Infinity")

# A key that can follow a dot bare. Wider than jq's identifiers (jq needs
# quotes for `left-pad`) because nothing else in this grammar uses `-`.
_BARE_KEY_RE = re.compile(r"[\w$-]+")
_INDEX_RE = re.compile(r"-?[0-9]+")
_COLON_RE = re.compile(r"[ \t]*:[ \t]*")
# From the end of a member to the end of its line, when nothing else is on it
# but an optional `//` comment.
_REST_OF_LINE_RE = re.compile(r"[ \t]*(?://[^\n]*)?\r?\n")

_KIND_NAMES = {
    "object": "an object",
    "array": "an array",
    "string": "a string",
    "number": "a number",
}


class _Node:
    """One value and the span of text it occupies, `text[start:end]`."""

    __slots__ = ("kind", "start", "end", "members")

    def __init__(self, kind, start, end, members=None):
        self.kind = kind
        self.start = start
        self.end = end
        self.members = members  # a list for objects and arrays, else None


class _Member:
    """
    One entry of an object or array.

    `start` is where the entry begins: its key in an object, its value in an
    array. `comma` is the position of the comma after it, or None.
    """

    __slots__ = ("key", "start", "key_end", "value", "comma")

    def __init__(self, key, start, key_end, value):
        self.key = key
        self.start = start
        self.key_end = key_end
        self.value = value
        self.comma = None


class _Parser:
    def __init__(self, text):
        self.text = text
        self.depth = 0
        # Saw a comment or a trailing comma: the dialect, not strict JSON.
        self.lenient = False
        # Saw whitespace inside the document. A file with none is minified,
        # and additions to it should not be the only spaces in the file.
        self.spaced = False

    def fail(self, message, pos):
        line = self.text.count("\n", 0, pos) + 1
        column = pos - self.text.rfind("\n", 0, pos)
        raise EditError(f"not valid JSON: {message} at line {line}, column {column}")

    def skip(self, i):
        """Step over whitespace and comments."""
        text = self.text
        n = len(text)
        start = i
        while i < n:
            if text[i] in _WS:
                i += 1
            elif text.startswith("//", i):
                self.lenient = True
                end = text.find("\n", i)
                i = n if end < 0 else end
            elif text.startswith("/*", i):
                self.lenient = True
                end = text.find("*/", i + 2)
                if end < 0:
                    self.fail("unterminated comment", i)
                i = end + 2
            else:
                break
        if i > start and self.depth:
            self.spaced = True
        return i

    def document(self):
        text = self.text
        i = self.skip(1 if text.startswith("﻿") else 0)
        if i >= len(text):
            self.fail("empty document", i)
        root = self.value(i)
        end = self.skip(root.end)
        if end < len(text):
            self.fail("unexpected text after the document", end)
        return root

    def value(self, i):
        text = self.text
        head = text[i:i + 1]
        if head == "{":
            return self.container(i, "object", "}")
        if head == "[":
            return self.container(i, "array", "]")
        if head == '"':
            match = _STRING_RE.match(text, i)
            if not match:
                self.fail("bad string", i)
            return _Node("string", i, match.end())
        for word in _LITERALS:
            if text.startswith(word, i):
                return _Node("literal", i, i + len(word))
        match = _NUMBER_RE.match(text, i)
        if match:
            return _Node("number", i, match.end())
        self.fail("expected a value", i)

    def container(self, i, kind, close):
        text = self.text
        node = _Node(kind, i, None, [])
        self.depth += 1
        j = self.skip(i + 1)
        while True:
            if j >= len(text):
                self.fail(f"unclosed {kind}", i)
            if text[j] == close:
                break
            if kind == "object":
                match = _STRING_RE.match(text, j)
                if not match:
                    self.fail("expected a key in double quotes", j)
                k = self.skip(match.end())
                if text[k:k + 1] != ":":
                    self.fail("expected ':'", k)
                value = self.value(self.skip(k + 1))
                member = _Member(json.loads(match.group()), j, match.end(), value)
            else:
                value = self.value(j)
                member = _Member(None, j, j, value)
            node.members.append(member)
            j = self.skip(value.end)
            if text[j:j + 1] == ",":
                member.comma = j
                j = self.skip(j + 1)
                if text[j:j + 1] == close:
                    self.lenient = True
            elif text[j:j + 1] != close:
                self.fail(f"expected ',' or '{close}'", j)
        self.depth -= 1
        node.end = j + 1
        return node


def _parse(text):
    parser = _Parser(text)
    try:
        return parser.document(), parser
    except RecursionError:
        raise EditError("not valid JSON: nested too deeply")


# --- paths -----------------------------------------------------------------


def parse_path(path, kind="JSON"):
    """
    `.a.b[0]["odd key"]` -> ["a", "b", 0, "odd key"], and `.` -> [].

    Keys are strings and array indexes are ints, so the two cannot be mixed
    up later. A leading `$` is accepted and ignored, for anyone who writes
    JSONPath out of habit. `kind` names the format in the error message:
    yamledit reads its paths with this function too.
    """
    s = path.strip()
    if s.startswith("$"):
        s = s[1:] or "."
    if s == ".":
        return []

    def bad(why):
        return EditError(
            f"bad path `{path}`: {why} ({kind} paths look like .name.items[0])"
        )

    def quoted(i):
        if s[i] == '"':
            match = _STRING_RE.match(s, i)
            if not match:
                raise bad("unterminated string")
            return json.loads(match.group()), match.end()
        end = s.find("'", i + 1)
        if end < 0:
            raise bad("unterminated string")
        return s[i + 1:end], end + 1

    if not s or s[0] not in ".[":
        raise bad("it has to start with `.`")
    segments = []
    i, n = 0, len(s)
    while i < n:
        if s[i] == ".":
            i += 1
            if s[i:i + 1] == "[":
                continue
            if s[i:i + 1] in ('"', "'"):
                key, i = quoted(i)
            else:
                match = _BARE_KEY_RE.match(s, i)
                if not match:
                    raise bad("expected a key after `.`")
                key, i = match.group(), match.end()
            segments.append(key)
        elif s[i] == "[":
            i += 1
            while s[i:i + 1] == " ":
                i += 1
            if s[i:i + 1] in ('"', "'"):
                key, i = quoted(i)
                segments.append(key)
            else:
                match = _INDEX_RE.match(s, i)
                if not match:
                    raise bad("expected a number or a quoted key inside `[ ]`")
                segments.append(int(match.group()))
                i = match.end()
            while s[i:i + 1] == " ":
                i += 1
            if s[i:i + 1] != "]":
                raise bad("expected `]`")
            i += 1
        else:
            raise bad(f"unexpected `{s[i]}`")
    return segments


def show_path(segments):
    """A path back in the form it is written, for messages."""
    out = ""
    for seg in segments:
        if isinstance(seg, int):
            out += f"[{seg}]"
        elif _BARE_KEY_RE.fullmatch(seg):
            out += f".{seg}"
        else:
            out += ("" if out else ".") + f"[{json.dumps(seg, ensure_ascii=False)}]"
    return out or "."


def _describe(node, text):
    return _KIND_NAMES.get(node.kind) or text[node.start:node.end]


def _child(node, seg, where, text):
    """The member `seg` names in `node`, or None when there is none."""
    if isinstance(seg, str):
        if node.kind != "object":
            raise EditError(f"{where} is {_describe(node, text)}, not an object")
        # The last of two equal keys is the one every JSON reader keeps.
        for member in reversed(node.members):
            if member.key == seg:
                return member
        return None
    if node.kind != "array":
        raise EditError(f"{where} is {_describe(node, text)}, not an array")
    count = len(node.members)
    index = seg + count if seg < 0 else seg
    return node.members[index] if 0 <= index < count else None


def _walk(root, segments, text):
    """
    Follow a path for as long as it exists.

    Returns (node, parent, member, found): the deepest value reached, the
    container and member it was reached through (None at the root), and how
    many segments were followed. found == len(segments) means the whole
    path exists.
    """
    node, parent, member = root, None, None
    for found, seg in enumerate(segments):
        child = _child(node, seg, show_path(segments[:found]), text)
        if child is None:
            return node, parent, member, found
        node, parent, member = child.value, node, child
    return node, parent, member, len(segments)


def _canon(node, text):
    """A value in a form that compares equal whatever its layout or key order."""
    if node.kind == "object":
        entries = {m.key: _canon(m.value, text) for m in node.members}
        return ("object", tuple(sorted(entries.items())))
    if node.kind == "array":
        return ("array", tuple(_canon(m.value, text) for m in node.members))
    raw = text[node.start:node.end]
    if node.kind == "string":
        return ("string", json.loads(raw))
    # Numbers compare as written: `1` and `1.0` are different requests.
    return (node.kind, raw)


# --- layout ----------------------------------------------------------------


class _Style:
    """How the document is laid out, so additions can match it."""

    __slots__ = ("nl", "unit", "tight")

    def __init__(self, text, root, parser):
        self.nl = "\r\n" if "\r\n" in text else "\n"
        self.unit = _indent_unit(text, root)
        self.tight = bool(root.members) and not parser.spaced


def _line_start(text, pos):
    return text.rfind("\n", 0, pos) + 1


def _line_indent(text, pos):
    """The leading whitespace of the line `pos` is on."""
    start = _line_start(text, pos)
    end = start
    while end < pos and text[end] in " \t":
        end += 1
    return text[start:end]


def _starts_line(text, pos):
    """True when only indentation comes before `pos` on its line."""
    return text[_line_start(text, pos):pos].strip(" \t") == ""


def _indent_unit(text, root):
    """One level of indentation, read off the first container that shows it."""
    pending = [root]
    while pending:
        node = pending.pop()
        if not node.members:
            continue
        first = node.members[0]
        if "\n" in text[node.start:first.start] and _starts_line(text, first.start):
            outer = _line_indent(text, node.start)
            inner = _line_indent(text, first.start)
            if inner.startswith(outer) and len(inner) > len(outer):
                return inner[len(outer):]
        pending.extend(m.value for m in reversed(node.members))
    return "  "


def _is_inline(node, text):
    """A non-empty object or array written on one line."""
    return bool(node.members) and "\n" not in text[node.start:node.end]


def _render(node, src, style, indent, multiline):
    """
    Write a value parsed from `src` in the document's layout.

    Scalars and keys are copied as their author spelled them (`1.10` stays
    `1.10`, an escaped string stays escaped). Only the whitespace between
    them is chosen here.
    """
    if node.members is None:
        return src[node.start:node.end]
    opener, closer = "{}" if node.kind == "object" else "[]"
    if not node.members:
        return opener + closer
    inner = indent + style.unit
    colon = ":" if style.tight and not multiline else ": "
    parts = []
    for member in node.members:
        part = _render(member.value, src, style, inner, multiline)
        if node.kind == "object":
            part = src[member.start:member.key_end] + colon + part
        parts.append(part)
    if multiline:
        joined = ("," + style.nl + inner).join(parts)
        return opener + style.nl + inner + joined + style.nl + indent + closer
    return opener + ("," if style.tight else ", ").join(parts) + closer


def _splice(text, edits):
    """Apply (start, end, replacement) edits, which must not overlap."""
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _replace(text, target, member, value, src, style):
    """Edits that put `value` where `target` is."""
    multiline = False
    if value.members:
        if target.members:
            multiline = not _is_inline(target, text)
        else:
            # Nothing to imitate: lay it out the way its surroundings are.
            multiline = member is None or _starts_line(text, member.start)
    indent = _line_indent(text, target.start)
    return [(target.start, target.end, _render(value, src, style, indent, multiline))]


def _insert(text, node, member, key, value, src, style):
    """
    Edits that add one entry at the end of the object or array `node`.

    `member` is the entry of the parent that holds `node` (None at the root)
    and `key` is the new entry's key as JSON text, or None for an array.
    """

    def entry(indent, multiline, colon):
        body = _render(value, src, style, indent, multiline)
        return body if key is None else key + colon + body

    members = node.members
    colon = ":" if style.tight else ": "

    if not members:
        interior = text[node.start + 1:node.end - 1]
        blank = interior.strip() == ""
        if member is None or _starts_line(text, member.start):
            base = _line_indent(text, node.start)
            inner = base + style.unit
            new = style.nl + inner + entry(inner, True, ": ")
            if blank:
                return [(node.start + 1, node.end - 1, new + style.nl + base)]
            return [(node.start + 1, node.start + 1, new)]
        new = entry("", False, colon)
        if blank:
            return [(node.start + 1, node.end - 1, new)]
        return [(node.start + 1, node.start + 1, new + " ")]

    last = members[-1]
    # A trailing comma is a choice the file made. Keep making it.
    trailing = last.comma is not None
    after = last.comma + 1 if trailing else last.value.end
    lead = "" if trailing else ","
    tail = "," if trailing else ""
    if key is not None:
        between = text[last.key_end:last.value.start]
        if _COLON_RE.fullmatch(between):
            colon = between

    before = members[-2].value.end if len(members) > 1 else node.start + 1
    if "\n" in text[before:last.start]:
        # One entry per line. The new one copies the last one's indentation,
        # and stays on one line if the last one is the same kind of thing
        # and does: a row added under `[3, 4]` should not be opened up.
        indent = _line_indent(text, last.start)
        multiline = not (
            _is_inline(last.value, text) and last.value.kind == value.kind
        )
        new = style.nl + indent + entry(indent, multiline, colon) + tail
        eol = text.find("\n", after)
        eol = len(text) if eol < 0 else eol
        if eol > after and text[eol - 1] == "\r":
            eol -= 1
        # Go below whatever else is on the last entry's line (a comment),
        # unless that is the closing bracket or a comment that runs on.
        if after < eol < node.end - 1 and "/*" not in text[after:eol]:
            edits = [(eol, eol, new)]
            if lead:
                edits.append((last.value.end, last.value.end, lead))
            return edits
        return [(after, after, lead + new)]

    if len(members) > 1:
        gap = text[members[-2].comma + 1:last.start]
        gap = gap if gap.strip() == "" else " "
    else:
        gap = "" if style.tight else " "
    return [(after, after, lead + gap + entry("", False, colon) + tail)]


def _delete(text, node, index):
    """Edits that remove entry `index` from the object or array `node`."""
    members = node.members
    member = members[index]
    prev = members[index - 1] if index else None
    nxt = members[index + 1] if index + 1 < len(members) else None
    after = member.comma + 1 if member.comma is not None else member.value.end

    if len(members) == 1:
        around = text[node.start + 1:member.start] + text[after:node.end - 1]
        if around.strip() == "":
            return [(node.start + 1, node.end - 1, "")]

    rest = _REST_OF_LINE_RE.match(text, after)
    if rest and _starts_line(text, member.start):
        # The entry has its lines to itself: take the lines.
        edits = [(_line_start(text, member.start), rest.end(), "")]
        if member.comma is None and prev is not None:
            edits.append((prev.comma, prev.comma + 1, ""))
        return edits
    if nxt is not None:
        return [(member.start, nxt.start, "")]
    if prev is not None:
        if member.comma is not None:
            return [(prev.comma + 1, member.comma + 1, "")]
        return [(prev.value.end, member.value.end, "")]
    return [(member.start, after, "")]


# --- the three directives --------------------------------------------------


def _is_strict(text):
    """True when the standard library reads `text` as JSON."""
    try:
        json.loads(text[1:] if text.startswith("﻿") else text)
    except (ValueError, RecursionError):
        return False
    return True


def _parse_value(value):
    src = (value or "").strip()
    if not src:
        raise EditError("expected a JSON value after `=`")
    try:
        return _parse(src)[0], src
    except EditError:
        raise EditError(
            f"the value has to be JSON, and strings need double quotes: `{src}`"
        )


def _wrap(keys, src):
    """`src` nested inside one new object per key, outermost first."""
    for key in reversed(keys):
        src = "{" + json.dumps(key, ensure_ascii=False) + ":" + src + "}"
    return src


def edit(text, action, path, value=None):
    """
    Apply one directive to a JSON document.

    Returns the new text, or None when the document already says what the
    directive asks for. Raises EditError when it cannot be applied.
    """
    root, parser = _parse(text)
    segments = parse_path(path)
    style = _Style(text, root, parser)
    node, parent, member, found = _walk(root, segments, text)
    exists = found == len(segments)
    here = show_path(segments)

    if action == "del":
        if not segments:
            raise EditError("`.` is the whole document; use ! DELETE FILE")
        if not exists:
            return None
        edits = _delete(text, parent, parent.members.index(member))
        expect = None
    else:
        new_value, src = _parse_value(value)
        expect = _canon(new_value, src)
        if exists and action == "set":
            if _canon(node, text) == expect:
                return None
            edits = _replace(text, node, member, new_value, src, style)
        elif exists:
            if node.kind != "array":
                raise EditError(f"{here} is {_describe(node, text)}, not an array")
            # Arrays that get appended to are lists of distinct things
            # (keywords, files, plugins), and patches get run twice.
            if any(_canon(m.value, text) == expect for m in node.members):
                return None
            edits = _insert(text, node, member, None, new_value, src, style)
        else:
            missing = segments[found:]
            if isinstance(missing[0], int):
                count = len(node.members)
                raise EditError(
                    f"{show_path(segments[:found + 1])} is out of range: "
                    f"{show_path(segments[:found])} has {count} "
                    f"item{'' if count == 1 else 's'} (use ! APPEND to add one)"
                )
            if any(isinstance(seg, int) for seg in missing[1:]):
                raise EditError(
                    f"{show_path(segments[:found + 1])} does not exist, and the "
                    "path below it cannot be created because it has an array index"
                )
            if action == "append":
                src = "[" + src + "]"
            src = _wrap(missing[1:], src)
            new_value = _parse(src)[0]
            key = json.dumps(missing[0], ensure_ascii=False)
            edits = _insert(text, node, member, key, new_value, src, style)

    new = _splice(text, edits)
    _verify(text, new, parser, action, segments, expect)
    return new


def _verify(old, new, parser, action, segments, expect):
    """
    Read the result back before anyone writes it.

    The edit was computed from character offsets. If one of them is ever
    wrong the damage is a corrupted config file, so the result has to parse,
    has to still be strict JSON if the original was, and has to hold the
    value at the path. Costs one more parse of a file that is rarely large.
    """
    problem = None
    try:
        root, _ = _parse(new)
    except EditError as e:
        problem = str(e)
    else:
        if not parser.lenient and _is_strict(old) and not _is_strict(new):
            problem = "the result is not strict JSON"
        elif action != "del":
            node, _parent, _member, found = _walk(root, segments, new)
            if found != len(segments):
                problem = "the value did not land at the path"
            elif action == "set" and _canon(node, new) != expect:
                problem = "the value at the path is not the one asked for"
            elif action == "append" and not any(
                _canon(m.value, new) == expect for m in node.members or []
            ):
                problem = "the value is not in the array"
    if problem:
        raise EditError(
            f"internal error, nothing was changed ({problem}). "
            "Please report this, and use a search/replace block meanwhile"
        )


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
