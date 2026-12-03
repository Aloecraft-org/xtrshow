#!/usr/bin/env python3

# ./xtrshow/yamledit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
Set, delete and append values in a YAML document without reformatting it.

Loading a YAML file and dumping it again loses the comments, the blank
lines, the quoting and the choice between `[a, b]` and a list down the page.
Round-trip libraries keep most of that and still change some of it. So, like
jsonedit, this module finds where every value sits in the text and splices
only the span that changes. Every byte outside the edit stays as it was.

Reading YAML correctly is not a job for a few regular expressions, and the
standard library has no reader for it. This is the one editor that needs a
package: ruamel.yaml, installed by the `xtrshow[yaml]` extra and imported
only when a patch first touches a YAML file. Its parser says what the
document means and where each node starts; the layout work (where an entry
ends, where its dash and colon are) is done here, because the parser's
positions for those are loose.

Paths are the JSON ones: `.name`, `.a.b`, `.items[0]`, `.items[-1]`,
`.["odd key"]`, and `.` for the whole document. A file that holds several
documents takes the document's number first: `[1].spec.replicas`.

A value is one line of YAML, which a JSON value also is: `8080`, `"text"`,
`plain text`, `[a, b]`, `{name: Test, run: pytest}`.
"""
import json
import re

from xtrshow.jsonedit import parse_path, show_path
from xtrshow.structedit import EditError

_INSTALL = (
    "YAML files need the ruamel.yaml package, which is not installed. "
    'Install it with: pip install "xtrshow[yaml]"'
)

_BOM = "﻿"
_SPACE = " \t\r\n"
_ANCHOR_RE = re.compile(r"&[^\s,\[\]{}]+")
_TAG_RE = re.compile(r"!<[^>\s]*>|![^\s,\[\]{}]*")
_BLANK_LINE_RE = re.compile(r"\n[ \t\r]*\n")
# From the end of a flow entry to the end of its line, when nothing else is
# on it but an optional comment.
_REST_OF_LINE_RE = re.compile(r"[ \t]*(?:#[^\n]*)?\r?\n")
_FLOW_INDICATOR_RE = re.compile(r"[,\[\]{}]")

# The spellings of "nothing". They compare equal to one another.
_NULLS = ("", "~", "null", "Null", "NULL")
# Plain words that some YAML reader takes for something other than a string:
# YAML 1.1 reads `yes` and `on` as booleans, and 1.2 does not. (1.1 lists `y`
# and `n` too, but the readers in use never took those up.)
_WORDS = frozenset(
    ("true", "false", "yes", "no", "on", "off", "null", ".inf", ".nan")
)
# How a plain scalar starts when it can only be a string. Anything that
# starts with a digit, a sign or other punctuation might be a number, a date
# or an indicator to one reader or another, and is compared as written.
_STRINGY_RE = re.compile(r"[^\W\d]|[/$]|\.(?!\d)")
# A key that can be written without quotes anywhere, flow collections included.
_PLAIN_KEY_RE = re.compile(r"[^\W\d][\w./$@+-]*")


# --- the document as the parser sees it, with positions ----------------------


class _Node:
    """
    One value and where it sits in the text.

    `text[start:end]` is the value with its anchor and tag, `pend` is where
    the anchor and tag stop, and `cstart` is where the content itself begins.
    For a value that is not written at all (`key:` and nothing after it),
    all four are the place it would go and `lead` is what has to be written
    in front of it.
    """

    __slots__ = (
        "kind",     # "map", "seq", "scalar" or "alias"
        "start", "pend", "cstart", "end",
        "anchor",   # the name after `&`, or None
        "tag",      # the tag as written and resolved (`!Ref`), or None
        "value",    # a scalar's text; an alias's name
        "style",    # a scalar's quoting: None, "'", '"', "|" or ">"
        "members",  # a list for a map or seq, else None
        "flow",     # a map or seq written with `{ }` or `[ ]`
        "ok",       # False for a map or seq whose layout cannot be rearranged
        "lead",
        "target",   # the node an alias points to
        "text",     # set on a node made here rather than read: how to write it
    )

    def __init__(self, kind):
        self.kind = kind
        self.start = self.pend = self.cstart = self.end = 0
        self.anchor = self.tag = self.value = self.style = None
        self.members = None
        self.flow = False
        self.ok = True
        self.lead = ""
        self.target = None
        self.text = None


class _Member:
    """
    One entry of a mapping or sequence.

    `start` is where the entry begins: its key, or its dash in a block
    sequence. `mark` is the position of its `:` or `-`, when it has one.
    `comma` is the position of the comma after it in a flow collection.
    """

    __slots__ = ("key", "name", "start", "mark", "value", "comma")

    def __init__(self, key, start, mark, value):
        self.key = key
        # What a path calls this entry: the key's text, however it is quoted.
        self.name = key.value if key is not None and key.kind == "scalar" else None
        self.start = start
        self.mark = mark
        self.value = value
        self.comma = None


class _Doc:
    """One document of the stream. `marker_end` is just past its `---`."""

    __slots__ = ("root", "marker_end")

    def __init__(self, root, marker_end):
        self.root = root
        self.marker_end = marker_end


class _NoAnchor(EditError):
    """An alias with nothing to point to."""

    def __init__(self, name):
        super().__init__(f"not valid YAML: *{name} has no anchor &{name} to point to")
        self.name = name


def _events(text):
    """The parser's events for `text`, as a list."""
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.error import MarkedYAMLError, YAMLError
    except ImportError:
        raise EditError(_INSTALL)
    # The pure Python parser: its marks count characters, which is what the
    # splices need, and it is the one that is always there.
    yaml = YAML(typ="safe", pure=True)
    try:
        return list(yaml.parse(text))
    except MarkedYAMLError as e:
        mark = e.problem_mark or e.context_mark
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise EditError(f"not valid YAML: {e.problem or e.context}{where}")
    except YAMLError as e:
        raise EditError(f"not valid YAML: {e}")
    except RecursionError:
        raise EditError("not valid YAML: nested too deeply")


def _lost(text, pos):
    line = text.count("\n", 0, pos) + 1
    return EditError(
        f"the layout near line {line} is one SET, DEL and APPEND cannot "
        "follow; use a search/replace block for this change"
    )


class _Reader:
    """
    Turns the parser's events into nodes.

    The events say what each node is and, for most, where it starts. They do
    not say where a block mapping or sequence ends, where a dash, colon or
    comma is, or where a value that is not written would go, so those are
    worked out here by walking the text between one node and the next. Only
    whitespace, comments and those indicators can be there.
    """

    def __init__(self, text, loose=False):
        self.text = text
        self.events = _events(text)
        self.at = 0
        self.anchors = {}
        # A value on its way into a document may use an alias the document
        # defines, so an alias with no anchor is not an error yet.
        self.loose = loose

    def next(self):
        event = self.events[self.at]
        self.at += 1
        return event

    def upcoming(self, name):
        return type(self.events[self.at]).__name__ == name

    def skip(self, i):
        """Step over whitespace and comments."""
        text = self.text
        n = len(text)
        while i < n:
            if text[i] in _SPACE:
                i += 1
            elif text[i] == "#":
                end = text.find("\n", i)
                i = n if end < 0 else end
            else:
                break
        return i

    def stream(self):
        docs = []
        self.next()
        while self.upcoming("DocumentStartEvent"):
            start = self.next()
            self.anchors = {}
            if start.explicit:
                marker_end = start.end_mark.index
                root = self.node(marker_end, " ")
            else:
                marker_end = None
                root = self.node(start.start_mark.index, "")
            self.next()
            docs.append(_Doc(root, marker_end))
        return docs

    def props(self, node, count):
        """Where the anchor and tag in front of a node stop."""
        text = self.text
        i = node.start
        for _ in range(count):
            i = self.skip(i)
            match = _ANCHOR_RE.match(text, i) or _TAG_RE.match(text, i)
            if not match:
                raise _lost(text, i)
            i = match.end()
        return i

    def node(self, after, lead):
        """
        Read one node. `after` is where it would start if it turns out not
        to be written, and `lead` what would have to come before it there.
        """
        event = self.next()
        name = type(event).__name__
        text = self.text

        if name == "AliasEvent":
            node = _Node("alias")
            node.start = node.pend = node.cstart = event.start_mark.index
            node.end = event.end_mark.index
            node.value = event.anchor
            node.target = self.anchors.get(event.anchor)
            if node.target is None and not self.loose:
                raise _NoAnchor(event.anchor)
            return node

        kinds = {"ScalarEvent": "scalar", "MappingStartEvent": "map"}
        node = _Node(kinds.get(name, "seq"))
        node.start = event.start_mark.index
        node.anchor = event.anchor
        node.tag = event.tag
        count = (node.anchor is not None) + (node.tag is not None)
        if node.anchor is not None:
            self.anchors[node.anchor] = node

        if node.kind == "scalar":
            node.value = event.value
            node.style = event.style or None
            end = event.end_mark.index
            if event.value == "" and node.style is None:
                # Not written. Without an anchor or tag the parser puts it
                # wherever the next token happens to be, which can be lines
                # further down, so place it where it would be written.
                if count:
                    node.pend = self.props(node, count)
                    node.cstart = node.end = max(node.pend, end)
                else:
                    node.start = node.pend = node.cstart = node.end = after
                node.lead = lead
                return node
            node.pend = self.props(node, count)
            node.cstart = self.skip(node.pend)
            if node.style in ("|", ">"):
                end = self.block_scalar_end(node.cstart, end)
            node.end = end
            return node

        node.flow = bool(event.flow_style)
        node.members = []
        node.pend = self.props(node, count)
        node.cstart = self.skip(node.pend)
        if node.flow:
            self.flow_members(node)
        else:
            self.block_members(node)
        return node

    def block_scalar_end(self, cstart, end):
        """
        Where a `|` or `>` scalar's last line of content ends.

        The parser's end is past every blank line that follows, which for
        most block scalars are not content. For a `|+` they are, all but
        the last line break.
        """
        text = self.text
        header = text[cstart:_eol(text, cstart)].split("#")[0]
        if "+" in header:
            if end > cstart and text[end - 1] == "\n":
                end -= 1
                if text[end - 1] == "\r":
                    end -= 1
            return end
        return cstart + len(text[cstart:end].rstrip(_SPACE))

    def block_members(self, node):
        text = self.text
        closer = "MappingEndEvent" if node.kind == "map" else "SequenceEndEvent"
        pos = node.cstart
        while not self.upcoming(closer):
            pos = self.skip(pos)
            if node.kind == "seq":
                if text[pos:pos + 1] != "-":
                    raise _lost(text, pos)
                member = _Member(None, pos, pos, self.node(pos + 1, " "))
            else:
                member = self.pair(node, pos)
            node.members.append(member)
            pos = member.value.end
        self.next()
        node.end = pos

    def flow_members(self, node):
        text = self.text
        closer = "MappingEndEvent" if node.kind == "map" else "SequenceEndEvent"
        # `[a: 1]` holds a mapping that has no braces of its own.
        closed = text[node.cstart:node.cstart + 1] in ("{", "[")
        if not closed:
            node.ok = False
        pos = node.cstart + 1 if closed else node.cstart
        while not self.upcoming(closer):
            pos = self.skip(pos)
            if node.kind == "seq":
                value = self.node(pos, "")
                member = _Member(None, value.start, None, value)
            else:
                member = self.pair(node, pos)
            node.members.append(member)
            pos = member.value.end
            if closed:
                at = self.skip(pos)
                if text[at:at + 1] == ",":
                    member.comma = at
                    pos = at + 1
        event = self.next()
        node.end = event.end_mark.index if closed else pos

    def pair(self, node, pos):
        """One `key: value` of the mapping `node`, whose key starts at `pos`."""
        text = self.text
        explicit = text[pos:pos + 1] == "?" and text[pos + 1:pos + 2] in (
            "", " ", "\t", "\r", "\n",
        )
        if explicit:
            # `? key` on its own line, with `: value` below it.
            node.ok = False
            key = self.node(pos + 1, " ")
        else:
            key = self.node(pos, "")
        if key.start == key.end:
            node.ok = False
        at = key.end
        if explicit or node.flow:
            at = self.skip(at)
        else:
            while text[at:at + 1] in (" ", "\t"):
                at += 1
        if text[at:at + 1] == ":":
            mark = at
            value = self.node(at + 1, " ")
        else:
            # A key and nothing else: `{a, b}`, or a lone `? key`.
            mark = None
            if not node.flow:
                node.ok = False
            value = self.node(key.end, ": ")
            if value.start != value.end:
                raise _lost(text, at)
        return _Member(key, pos if explicit else key.start, mark, value)


def _read(text, loose=False):
    try:
        return _Reader(text, loose).stream()
    except RecursionError:
        raise EditError("not valid YAML: nested too deeply")


# --- positions in the text ---------------------------------------------------


def _line_start(text, pos):
    start = text.rfind("\n", 0, pos) + 1
    if start == 0 and text.startswith(_BOM):
        return 1
    return start


def _eol(text, pos):
    """Where the line `pos` is on ends: at its line break, or the text's end."""
    end = text.find("\n", pos)
    if end < 0:
        return len(text)
    if end > pos and text[end - 1] == "\r":
        return end - 1
    return end


def _after_break(text, eol):
    """The start of the line after the one that ends at `eol`."""
    if text.startswith("\r\n", eol):
        return eol + 2
    if text.startswith("\n", eol):
        return eol + 1
    return eol


def _col(text, pos):
    return pos - _line_start(text, pos)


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


def _comment(text, start, end):
    """
    The comment in `text[start:end]`, which is the rest of a line after a
    value. Empty when there is none. Anything else there means the layout
    is not what this module took it for.
    """
    rest = text[start:end].strip()
    if rest and not rest.startswith("#"):
        raise _lost(text, start)
    return rest


# --- what a value means ------------------------------------------------------


def _is_stringy(value):
    """True for a plain scalar that every YAML reader takes for a string."""
    return bool(_STRINGY_RE.match(value)) and value.lower() not in _WORDS


def _is_blank(node):
    """A value that is not written: `key:` with nothing after it."""
    return node.kind == "scalar" and node.style is None and node.value == ""


def _scalar_sense(node):
    """
    A scalar in a form that compares equal however it is quoted.

    `"web"`, `'web'` and `web` are one string. `1`, `1.0` and `"1"` are
    three different requests, as they are in jsonedit, and so are `yes` and
    `"yes"`: whether a plain `yes` is a string depends on who reads it.
    """
    if node.tag is not None:
        return ("tag", node.tag, node.value)
    if node.style is not None:
        return ("str", node.value)
    if node.value in _NULLS:
        return ("null",)
    if _is_stringy(node.value):
        return ("str", node.value)
    return ("plain", node.value)


def _model(node):
    """
    What a node says, apart from how it is laid out.

    Lists rather than tuples, because edit() applies each directive to the
    model as well as to the text, and then checks the two against each other.
    """
    if node.kind == "alias":
        return ["alias", node.value]
    if node.kind == "scalar":
        return ["scalar", node.anchor, _scalar_sense(node)]
    if node.kind == "map":
        entries = [[_model(m.key), _model(m.value)] for m in node.members]
        return ["map", node.anchor, node.tag, entries]
    return ["seq", node.anchor, node.tag, [_model(m.value) for m in node.members]]


def _freeze(model, anchors=True):
    """A model as nested tuples, with a mapping's entries in a fixed order."""
    kind = model[0]
    if kind == "alias":
        return ("alias", model[1])
    anchor = (model[1] or "") if anchors else ""
    if kind == "scalar":
        return ("scalar", anchor) + model[2]
    tag = model[2] or ""
    if kind == "map":
        entries = sorted(
            (_freeze(key, anchors), _freeze(value, anchors))
            for key, value in model[3]
        )
        return ("map", anchor, tag, tuple(entries))
    return ("seq", anchor, tag, tuple(_freeze(item, anchors) for item in model[3]))


def _sense(node):
    """A value for comparing with another: its anchors do not count."""
    return _freeze(_model(node), anchors=False)


def _describe(node, text):
    if node.kind == "map":
        return "a mapping"
    if node.kind == "seq":
        return "a sequence"
    if node.kind == "alias":
        return f"the alias *{node.value}"
    if node.cstart == node.end:
        return "empty"
    shown = text[node.cstart:node.end].splitlines()[0]
    return shown if len(shown) <= 40 else shown[:37] + "..."


# --- paths -------------------------------------------------------------------


def _child(node, seg, where, text):
    """The member `seg` names in `node`, or None when there is none."""
    if node.kind == "alias":
        raise EditError(
            f"{where} is the alias *{node.value}: change the value where "
            f"&{node.value} is defined, or SET {where} to replace the alias"
        )
    if isinstance(seg, str):
        if node.kind == "map":
            # The last of two equal keys is the one readers keep.
            for member in reversed(node.members):
                if member.name == seg:
                    return member
            return None
        if _is_blank(node):
            return None
        raise EditError(f"{where} is {_describe(node, text)}, not a mapping")
    if node.kind == "seq":
        count = len(node.members)
        index = seg + count if seg < 0 else seg
        return node.members[index] if 0 <= index < count else None
    if _is_blank(node):
        return None
    raise EditError(f"{where} is {_describe(node, text)}, not a sequence")


def _inherits(node, name, seen=()):
    """True when the mapping `node` gets the key `name` through a `<<` merge."""
    for member in node.members:
        if member.name != "<<" or member.key.style is not None:
            continue
        sources = [member.value]
        if member.value.kind == "seq":
            sources = [m.value for m in member.value.members]
        for source in sources:
            if source.kind == "alias":
                source = source.target
            if source is None or source.kind != "map" or id(source) in seen:
                continue
            if any(m.name == name for m in source.members):
                return True
            if _inherits(source, name, seen + (id(source),)):
                return True
    return False


# --- layout ------------------------------------------------------------------


class _Style:
    """How the file is laid out, so additions can match it."""

    __slots__ = ("nl", "unit", "offset", "dash", "flow_lists", "habits")

    def __init__(self, text, docs):
        self.nl = "\r\n" if "\r\n" in text else "\n"
        # `unit` is how far a mapping under a key is indented, and `offset`
        # how far a sequence under a key is: many files write the dashes
        # level with the key. `dash` is a sequence's dash with all but one
        # of the spaces after it: `-`, or `-  ` in a file that indents by
        # four. Each is read off the first place that shows it.
        self.unit = None
        self.offset = None
        self.dash = None
        # How the file writes the mappings and sequences under each key
        # name: above zero when mostly on one line. A lock file that has
        # `resolution: {integrity: ...}` forty times should get a forty-first.
        self.habits = {}
        flow = block = 0
        pending = [doc.root for doc in reversed(docs)]
        while pending:
            node = pending.pop()
            if not node.members:
                continue
            if node.kind == "seq" and _is_list(node):
                if node.flow:
                    flow += 1
                else:
                    block += 1
            if node.kind == "seq" and not node.flow and self.dash is None:
                self.dash = _dash_of(text, node.members[0])
            if node.kind == "map":
                for member in node.members:
                    if member.name is not None and _is_filled(member.value):
                        habit = (member.name, member.value.kind)
                        lean = 1 if member.value.flow else -1
                        self.habits[habit] = self.habits.get(habit, 0) + lean
            if node.kind == "map" and not node.flow:
                for member in node.members:
                    step = _step_of(text, member)
                    if step is None:
                        continue
                    if member.value.kind == "map":
                        if self.unit is None and step > 0:
                            self.unit = step
                    elif self.offset is None:
                        self.offset = step
            pending.extend(m.value for m in reversed(node.members))
        if self.dash is None:
            self.dash = "-"
        if self.unit is None:
            # No mapping under a key to go by: what is under a dash will do.
            self.unit = len(self.dash) + 1
        if self.offset is None:
            self.offset = self.unit
        self.flow_lists = flow > block


def _is_list(node):
    """A sequence of plain values: the kind that is often written `[a, b]`."""
    return all(m.value.kind in ("scalar", "alias") for m in node.members)


def _dash_of(text, member):
    """
    The dash of a block sequence entry and the spaces after it, bar one, or
    None when the entry does not show how wide that gap is.
    """
    value = member.value
    if value.start == value.end or value.start >= _eol(text, member.mark):
        return None
    return "-" + " " * (value.start - member.mark - 2)


def _step_of(text, member):
    """
    How far the block mapping or sequence under a key is indented from the
    key, or None when the key's value is not one or shares the key's line.
    """
    value = member.value
    if value.kind not in ("map", "seq") or value.flow or not value.members:
        return None
    if value.cstart < _eol(text, member.start):
        return None
    step = _col(text, value.cstart) - _col(text, member.start)
    return step if step >= 0 else None


def _step(text, node, kind, style):
    """The indentation for a new `kind` under a key of the mapping `node`."""
    for member in reversed(node.members):
        if member.value.kind == kind:
            step = _step_of(text, member)
            if step is not None and (step > 0 or kind == "seq"):
                return step
    return style.unit if kind == "map" else style.offset


def _dash(text, node, style):
    """The dash to write for a new entry of the block sequence `node`."""
    for member in reversed(node.members):
        dash = _dash_of(text, member)
        if dash is not None:
            return dash
    return style.dash


def _is_filled(node):
    """A mapping or sequence that has something in it."""
    return node.kind in ("map", "seq") and bool(node.members)


def _props(node, src):
    """A node's anchor and tag as written, or "" when it has neither."""
    return src[node.start:node.pend].strip()


def _raw(node, src):
    """A node as its author wrote it."""
    return node.text if node.text is not None else src[node.start:node.end]


def _join(props, body):
    return f"{props} {body}" if props and body else props or body


def _flow(node, src, props=None):
    """
    A value on one line, in the form that is valid inside `[ ]` and `{ }`.

    Scalars are copied as written, quotes and all. `props` replaces the
    value's own anchor and tag.
    """
    if props is None:
        props = _props(node, src)
    if node.kind == "alias" or node.text is not None and node.kind == "scalar":
        return _raw(node, src)
    if node.kind == "scalar":
        body = src[node.cstart:node.end]
        if node.style is None and _FLOW_INDICATOR_RE.search(body):
            # Fine as a plain scalar on a line of its own, but inside
            # brackets its commas and brackets would be taken for theirs.
            body = json.dumps(node.value, ensure_ascii=False)
        return _join(props, body) or "null"
    if node.text is None and node.flow and src[node.cstart:node.cstart + 1] in "{[":
        return _join(props, src[node.cstart:node.end])
    if node.kind == "map":
        parts = [
            f"{_flow(m.key, src)}: {_flow(m.value, src)}" for m in node.members
        ]
        return _join(props, "{" + ", ".join(parts) + "}")
    return _join(props, "[" + ", ".join(_flow(m.value, src) for m in node.members) + "]")


def _entry(head, value, src, style, width=None, flow=None, name=None):
    """
    The lines of one block entry: `head`, which is a `key:` or a dash, and
    the value after or under it.

    `width` is how far a mapping or sequence under a key is indented. With
    none this is a sequence entry, whose value starts on the line of the
    dash. `flow` says whether to keep a mapping or sequence on one line;
    left out, that goes by the key's `name` and the file's habits.
    """
    if value.kind == "scalar":
        body = _raw(value, src)
        return [f"{head} {body}" if body else head.rstrip()]
    if flow is None and _is_filled(value):
        flow = _wants_flow(value, style, None, name)
    if value.kind == "alias" or not value.members or flow:
        return [f"{head} {_flow(value, src)}"]
    props = _props(value, src)
    lines = _block(value, src, style)
    if width is None:
        pad = " " * (len(head) + 1)
        if not props:
            return [f"{head} {lines[0]}"] + [pad + line for line in lines[1:]]
    else:
        pad = " " * width
    return [_join(head.rstrip(), props)] + [pad + line for line in lines]


def _block(node, src, style):
    """
    A filled mapping or sequence as block lines, from its own left edge and
    without its own anchor and tag.
    """
    lines = []
    for member in node.members:
        if node.kind == "seq":
            lines += _entry(style.dash, member.value, src, style)
            continue
        key = member.key
        if key.kind not in ("scalar", "alias") or key.style in ("|", ">"):
            raise EditError("a key in the value is not a single scalar")
        head = _raw(key, src) + (" :" if key.kind == "alias" else ":")
        width = style.unit if member.value.kind == "map" else style.offset
        lines += _entry(head, member.value, src, style, width, None, member.name)
    return lines


def _key_text(name, like=None):
    """
    A new key as it should be written: bare when it can be, and quoted the
    way the key next to it is when that one is quoted.
    """
    quote = like.style if like is not None and like.kind == "scalar" else None
    if quote not in ("'", '"'):
        quote = None
    if quote is None and _PLAIN_KEY_RE.fullmatch(name) and _is_stringy(name):
        return name
    if quote == "'" and name.isprintable():
        return "'" + name.replace("'", "''") + "'"
    return json.dumps(name, ensure_ascii=False)


def _made(kind, members):
    """A mapping or sequence that is not in any text yet."""
    node = _Node(kind)
    node.members = members
    node.text = ""
    return node


def _made_key(name, text):
    key = _Node("scalar")
    key.value = name
    key.style = '"'
    key.text = text
    return key


def _wrap(keys, value, append):
    """
    `value` inside one new mapping per key, outermost first, and inside a
    new one-item sequence first when it is being appended.
    """
    if append:
        value = _made("seq", [_Member(None, 0, None, value)])
    for name in reversed(keys):
        key = _made_key(name, _key_text(name))
        value = _made("map", [_Member(key, 0, None, value)])
    return value


def _splice(text, edits):
    """Apply (start, end, replacement) edits, which must not overlap."""
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _sibling(node, kind):
    """The last filled `kind` among the entries of `node`, to imitate."""
    if node is None or not node.members:
        return None
    for member in reversed(node.members):
        if member.value.kind == kind and member.value.members:
            return member.value
    return None


def _wants_flow(value, style, like=None, name=None):
    """
    Whether a filled mapping or sequence should be written on one line.

    It goes by the nearest example: `like`, the value it replaces or the
    last one of its kind next to it; then how the file writes what is under
    the key `name` elsewhere; then, for a list of plain values, how the
    file writes most of those.
    """
    if like is not None:
        return like.flow
    lean = style.habits.get((name, value.kind), 0)
    if lean:
        return lean > 0
    return style.flow_lists and value.kind == "seq" and _is_list(value)


class _Slot:
    """
    Where a value hangs in a block layout.

    `after` is just past the `:`, `-` or `---` it follows, or None for a
    document that starts on a line of its own. `indent` is the indentation
    for the lines of a mapping or sequence put there. `gap` is set for a
    sequence entry: the spaces between its dash and the first of those
    lines, which shares the line of the dash.
    """

    __slots__ = ("after", "indent", "gap")

    def __init__(self, after, indent, gap=None):
        self.after = after
        self.indent = indent
        self.gap = gap


def _slot(text, style, doc, parent, member, node, kind):
    """The slot `node` is in, for a value of `kind` that is to go there."""
    if parent is None:
        marker = doc.marker_end
        if marker is not None and node.start <= _eol(text, marker):
            return _Slot(marker, "")
        return _Slot(None, " " * _col(text, node.start))
    if member.mark is None:
        raise _lost(text, member.start)
    after = member.mark + 1
    if parent.kind == "seq":
        gap = " " * len(_dash_of(text, member) or _dash(text, parent, style))
        return _Slot(after, " " * (_col(text, after) + len(gap)), gap)
    step = _step_of(text, member) if node.kind == kind else None
    if step is None:
        step = _step(text, parent, kind, style)
    return _Slot(after, " " * (_col(text, member.start) + step))


def _block_tail(node):
    """
    The `|` or `>` scalar that `node` ends in, or None when it does not end
    in one. What follows such a scalar can be part of its value: the line
    break after its last line, and after a `|+` every blank line too.
    """
    while node.members:
        node = node.members[-1].value
    if node.kind == "scalar" and node.style in ("|", ">"):
        return node
    return None


def _header(text, node):
    """A block scalar's first line: `|`, `>-`, `|+2`."""
    return text[node.cstart:_eol(text, node.cstart)].split("#")[0]


def _keeps_blank_lines(text, node):
    """True when `node` ends in a `|+` or `>+` scalar."""
    tail = _block_tail(node)
    return tail is not None and "+" in _header(text, tail)


def _put_unwritten(text, node, body):
    """Edits that write `body` where the value `node` was left out."""
    # Take the spaces after the colon too, so that the value does not end
    # up with a stray one behind it.
    end = node.end
    while text[end:end + 1] in (" ", "\t"):
        end += 1
    if text[end:end + 1] == "#":
        return [(node.start, end, f"{node.lead}{body} ")]
    return [(node.start, end, node.lead + body)]


def _put_inline(text, node, slot, body):
    """Edits that put the one-line `body` where `node` is."""
    if node.start == node.end:
        return _put_unwritten(text, node, body)
    after = slot.after
    if after is not None and node.start >= _eol(text, after):
        # The old value sits on the lines below its key or dash.
        comment = _comment(text, after, _eol(text, after))
        return [(after, node.end, " " + _join(body, comment))]
    return [(node.start, node.end, body)]


def _put_block(text, style, node, slot, props, lines):
    """Edits that put the block `lines` where `node` is."""
    nl = style.nl
    after = slot.after
    if after is None:
        new = (nl + slot.indent).join(lines)
        if props:
            new = props + nl + slot.indent + new
        return [(node.start, node.end, new)]
    first_eol = _eol(text, after)
    if node.end <= first_eol:
        # One line, or not written at all: a comment may follow it.
        comment = _comment(text, node.end, first_eol)
        end = first_eol
    elif node.start >= first_eol:
        comment = _comment(text, after, first_eol)
        end = node.end
    else:
        comment = ""
        end = node.end
    if slot.gap is not None and not props:
        new = slot.gap + _join(lines[0], comment)
        rest = lines[1:]
    else:
        new = "".join(" " + part for part in (props, comment) if part)
        rest = lines
    new += "".join(nl + slot.indent + line for line in rest)
    return [(after, end, new)]


def _put(text, style, doc, parent, member, node, value, src, props=None):
    """
    Edits that put `value` where `node` is.

    `props` is the anchor and tag to write in front of it. Left out, the
    value brings its own tag, and the anchor of the node it replaces stays:
    an anchor names the place, and the aliases that use it should follow.
    """
    if props is None:
        props = _props(value, src)
        if node.anchor is not None and value.anchor is None:
            props = _join("&" + node.anchor, props)
    if parent is not None and parent.flow:
        body = _flow(value, src, props)
        if node.start == node.end:
            return _put_unwritten(text, node, body)
        return [(node.start, node.end, body)]
    slot = _slot(text, style, doc, parent, member, node, value.kind)
    if _is_filled(value):
        like = node if _is_filled(node) and node.kind == value.kind else None
        if like is None and parent is not None:
            like = _sibling(parent, value.kind)
        name = member.name if member is not None else None
        if not _wants_flow(value, style, like, name):
            lines = _block(value, src, style)
            return _put_block(text, style, node, slot, props, lines)
        body = _flow(value, src, props)
    elif value.kind == "scalar":
        body = _join(props, src[value.cstart:value.end])
    else:
        body = _flow(value, src, props)
    return _put_inline(text, node, slot, body)


def _own_comments(text, eol, col):
    """
    Where the comment lines that belong to an entry end, given where its
    last line does. They are the ones straight after it that are indented
    further than the entry itself is:

        galaxy_tags: []
          # List tags for your role here, one per line.
    """
    while True:
        start = _after_break(text, eol)
        if start == eol:
            return eol
        end = _eol(text, start)
        line = text[start:end]
        if not line.lstrip(" ").startswith("#"):
            return eol
        if len(line) - len(line.lstrip(" ")) <= col:
            return eol
        eol = end


def _insert_block(text, style, node, key, name, value, src):
    """
    Edits that add one entry at the end of the block mapping or sequence
    `node`. `key` is the new entry's key as it is to be written and `name`
    what it says, or both None for a sequence.
    """
    members = node.members
    last = members[-1]
    end = last.value.end
    eol = _eol(text, end)
    _comment(text, end, eol)
    col = _col(text, last.start)
    eol = _own_comments(text, eol, col)
    flow = None
    if _is_filled(value):
        flow = _wants_flow(value, style, _sibling(node, value.kind), name)
    if key is None:
        lines = _entry(_dash(text, node, style), value, src, style, None, flow)
    else:
        width = _step(text, node, value.kind, style)
        lines = _entry(key + ":", value, src, style, width, flow)
    pad = style.nl + " " * col
    new = "".join(pad + line for line in lines)
    # Entries set apart by blank lines: set the new one apart too.
    if (
        len(members) > 1
        and _BLANK_LINE_RE.search(text, members[-2].value.end, last.start)
        and not _keeps_blank_lines(text, last.value)
    ):
        new = style.nl + new
    return [(eol, eol, new)]


def _delete_block(text, node, index):
    """Edits that remove entry `index` from the block `node`, which has others."""
    members = node.members
    member = members[index]
    end = member.value.end
    eol = _eol(text, end)
    _comment(text, end, eol)
    if not _starts_line(text, member.start):
        # First on a line it shares with the dash above it: `- a: 1`. The
        # next entry moves up to take its place.
        if index:
            raise _lost(text, member.start)
        return [(member.start, members[1].start, "")]

    start = _line_start(text, member.start)
    eol = _own_comments(text, eol, _col(text, member.start))
    stop = _after_break(text, eol)
    # Where a blank line set the entry apart, one goes with it, so that
    # deleting does not leave two in a row or one at the end of a block.
    above = _line_start(text, start - 1) if start else start
    blank_above = above < start and text[above:start].strip() == ""
    below = _eol(text, stop)
    blank_below = stop < len(text) and text[stop:below].strip() == ""
    if index and _keeps_blank_lines(text, members[index - 1].value):
        # The entry above ends in a `|+` scalar. The blank lines above this
        # one are that scalar's, and any below would become its too.
        while blank_below:
            stop = _after_break(text, below)
            below = _eol(text, stop)
            blank_below = stop < len(text) and text[stop:below].strip() == ""
    elif blank_above and (blank_below or index == len(members) - 1):
        start = above
    elif blank_below and index == 0:
        stop = _after_break(text, below)
    if stop == len(text) and stop == eol and start:
        # The last line of a file that does not end in a line break: do not
        # leave it ending in one, unless the entry above needs it.
        if not (index and _block_tail(members[index - 1].value)):
            start -= 2 if text.endswith("\r\n", 0, start) else 1
    return [(start, stop, "")]


def _insert_flow(text, style, node, entry):
    """Edits that add `entry` at the end of the flow mapping or sequence `node`."""
    members = node.members
    inside = node.cstart + 1
    close = node.end - 1
    if not members:
        if text[inside:close].strip() == "":
            return [(inside, close, entry)]
        return [(inside, inside, entry + " ")]

    last = members[-1]
    # A trailing comma is a choice the file made. Keep making it.
    trailing = last.comma is not None
    after = last.comma + 1 if trailing else last.value.end
    lead = "" if trailing else ","
    tail = "," if trailing else ""
    before = members[-2].value.end if len(members) > 1 else inside
    if "\n" in text[before:last.start]:
        # One entry per line.
        new = style.nl + _line_indent(text, last.start) + entry + tail
        eol = _eol(text, after)
        if text[after:eol].strip().startswith("#") and eol < close:
            # Go below the comment on the last entry's line.
            edits = [(eol, eol, new)]
            if lead:
                edits.append((last.value.end, last.value.end, lead))
            return edits
        return [(after, after, lead + new)]
    if len(members) > 1:
        gap = text[members[-2].comma + 1:last.start]
        gap = gap if gap.strip() == "" else " "
    else:
        gap = " "
    return [(after, after, lead + gap + entry + tail)]


def _delete_flow(text, node, index):
    """Edits that remove entry `index` from the flow mapping or sequence `node`."""
    members = node.members
    member = members[index]
    prev = members[index - 1] if index else None
    nxt = members[index + 1] if index + 1 < len(members) else None
    after = member.comma + 1 if member.comma is not None else member.value.end
    inside = node.cstart + 1
    close = node.end - 1

    if len(members) == 1:
        if (text[inside:member.start] + text[after:close]).strip() == "":
            return [(inside, close, "")]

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


# --- the three directives ----------------------------------------------------


def _parse_value(value):
    """The node a directive's value stands for, and the text it was read from."""
    src = (value or "").strip()
    if not src:
        raise EditError("expected a value after `=`")
    try:
        docs = _read(src, loose=True)
    except EditError as e:
        raise EditError(f"the value has to be one line of YAML: `{src}` ({e})")
    if len(docs) == 1 and docs[0].marker_end is None:
        root = docs[0].root
        if root.kind == "scalar" and root.style in ("|", ">"):
            raise EditError(
                f"`{src}` starts a multi-line scalar in YAML, which a "
                "one-line value cannot hold; put the value in quotes"
            )
        if root.start == 0 and root.end == len(src):
            return root, src
    if "#" in src:
        raise EditError(
            f"`#` starts a comment in YAML, so part of the value `{src}` "
            "would be lost; put it in quotes"
        )
    raise EditError(f"the value has to be one line of YAML: `{src}`")


def _cannot_rearrange(node, where):
    if not node.ok:
        raise EditError(
            f"{where} is written with `? key` entries or as a bare "
            "`key: value` inside brackets, which SET, DEL and APPEND cannot "
            "add to or delete from; use a search/replace block"
        )


def _model_at(model, trail):
    """The part of a document's model that the path in `trail` leads to."""
    for parent, member in trail:
        entry = model[3][parent.members.index(member)]
        model = entry[1] if parent.kind == "map" else entry
    return model


def _model_put(models, which, trail, new):
    """Put `new` where `trail` leads in document `which`."""
    if not trail:
        models[which] = new
        return
    parent, member = trail[-1]
    holder = _model_at(models[which], trail[:-1])
    index = parent.members.index(member)
    if parent.kind == "map":
        holder[3][index][1] = new
    else:
        holder[3][index] = new


def edit(text, action, path, value=None):
    """
    Apply one directive to a YAML file.

    Returns the new text, or None when the file already says what the
    directive asks for. Raises EditError when it cannot be applied.
    """
    docs = _read(text)
    segments = parse_path(path, "YAML")
    style = _Style(text, docs)

    # Which document. One file can hold several, and then the path has to
    # say which one first.
    base = 0
    which = 0
    if len(docs) > 1:
        if not segments or not isinstance(segments[0], int):
            raise EditError(
                f"this file holds {len(docs)} YAML documents: start the path "
                "with the number of the one to change, as in `[0].name` for "
                "the first"
            )
        which = segments[0] + len(docs) if segments[0] < 0 else segments[0]
        if not 0 <= which < len(docs):
            raise EditError(
                f"[{segments[0]}] is out of range: this file holds "
                f"{len(docs)} YAML documents"
            )
        base = 1
    rest = segments[base:]

    def shown(count):
        return show_path(segments[:base + count])

    here = shown(len(rest))

    if action == "del" and not rest:
        if base:
            raise EditError(
                f"{here} is a whole document, which DEL does not remove; "
                "use a search/replace block"
            )
        raise EditError("`.` is the whole document; use ! DELETE FILE")

    models = [_model(doc.root) for doc in docs]

    if not docs:
        # Nothing but comments, or nothing at all.
        if action == "del":
            return None
        new_value, src = _parse_value(value)
        _no_index(rest, 0, shown, 0)
        made = _wrap(rest, new_value, action == "append")
        if _is_filled(made) and not _wants_flow(made, style):
            lines = [_props(made, src)] + _block(made, src, style)
            body = style.nl.join(line for line in lines if line)
        elif made.kind == "scalar":
            body = _raw(made, src)
        else:
            body = _flow(made, src)
        gap = style.nl if text.strip(_BOM) and not text.endswith("\n") else ""
        new = text + gap + body + style.nl
        _verify(text, new, [_freeze(_model(made))])
        return new

    doc = docs[which]
    node, trail, found = _walk(doc.root, rest, shown, text)
    parent, member = trail[-1] if trail else (None, None)
    exists = found == len(rest)

    if action == "del":
        if not exists:
            if node.kind == "map" and _inherits(node, rest[found]):
                raise EditError(
                    f"{shown(found + 1)} is not written here: it comes in "
                    "through the merge key `<<`. Delete it where it is defined"
                )
            return None
        _cannot_rearrange(parent, shown(len(rest) - 1))
        index = parent.members.index(member)
        if len(parent.members) > 1:
            if parent.flow:
                edits = _delete_flow(text, parent, index)
            else:
                edits = _delete_block(text, parent, index)
        elif parent.flow:
            edits = _delete_flow(text, parent, index)
        else:
            # Its only entry. A block mapping or sequence cannot be empty,
            # so what is left is written `{}` or `[]`, which keeps its kind.
            above, holder = trail[-2] if len(trail) > 1 else (None, None)
            slot = _slot(text, style, doc, above, holder, parent, parent.kind)
            empty = "{}" if parent.kind == "map" else "[]"
            body = _join(_props(parent, text), empty)
            edits = _put_inline(text, parent, slot, body)
        del _model_at(models[which], trail[:-1])[3][index]
    else:
        new_value, src = _parse_value(value)
        want = _sense(new_value)
        if exists and action == "set":
            if _sense(node) == want:
                return None
            edits = _put(text, style, doc, parent, member, node, new_value, src)
            new = _model(new_value)
            if new[0] != "alias" and new[1] is None and node.anchor is not None:
                new[1] = node.anchor
            _model_put(models, which, trail, new)
        elif exists and not (node.kind == "seq" or _is_blank(node)):
            raise EditError(f"{here} is {_describe(node, text)}, not a sequence")
        elif exists and node.kind == "seq" and node.members:
            # Sequences that get appended to are lists of distinct things
            # (steps, hosts, plugins), and patches get run twice.
            if any(_sense(m.value) == want for m in node.members):
                return None
            _cannot_rearrange(node, here)
            if node.flow:
                edits = _insert_flow(text, style, node, _flow(new_value, src))
            else:
                edits = _insert_block(
                    text, style, node, None, None, new_value, src
                )
            _model_at(models[which], trail)[3].append(_model(new_value))
        else:
            missing = rest[found:]
            if missing:
                _no_index(missing, found, shown, len(node.members or ()))
            append = action == "append"
            if missing and node.kind == "map" and _inherits(node, missing[0]):
                if append or len(missing) > 1:
                    raise EditError(
                        f"{shown(found + 1)} is not written here: it comes "
                        "in through the merge key `<<`. Change it where it "
                        "is defined, or SET the whole of it here"
                    )
            if _is_filled(node):
                # A new key at the end of a mapping that has others.
                _cannot_rearrange(node, shown(found))
                inner = _wrap(missing[1:], new_value, append)
                key = _key_text(missing[0], node.members[-1].key)
                if node.flow:
                    entry = f"{key}: {_flow(inner, src)}"
                    edits = _insert_flow(text, style, node, entry)
                else:
                    edits = _insert_block(
                        text, style, node, key, missing[0], inner, src
                    )
                made_key = _made_key(missing[0], key)
                _model_at(models[which], trail)[3].append(
                    [_model(made_key), _model(inner)]
                )
            else:
                # Nothing is there yet: an unwritten value, `{}` or `[]`.
                made = _wrap(missing, new_value, append)
                new = _model(made)
                if parent is not None and parent.flow and node.members is not None:
                    _cannot_rearrange(node, shown(found))
                    inner = made.members[0]
                    entry = _flow(inner.value, src)
                    if inner.key is not None:
                        entry = f"{_raw(inner.key, src)}: {entry}"
                    edits = _insert_flow(text, style, node, entry)
                    new[1], new[2] = node.anchor, node.tag
                elif node.members is not None:
                    # An empty collection keeps its anchor and its tag.
                    props = _props(node, text)
                    edits = _put(
                        text, style, doc, parent, member, node, made, src, props
                    )
                    new[1], new[2] = node.anchor, node.tag
                else:
                    edits = _put(text, style, doc, parent, member, node, made, src)
                    new[1] = node.anchor
                _model_put(models, which, trail, new)

    if any(start >= len(text) for start, _end, _new in edits):
        _no_open_scalar(text, docs[-1].root)
    new = _splice(text, edits)
    _verify(text, new, [_freeze(model) for model in models])
    return new


def _no_open_scalar(text, root):
    """
    Refuse to add a line after a `|` or `>` scalar that the end of the file
    cuts short.

    Such a scalar has no line break after its last line, so its value has
    none either. Any line added below gives it one, and that would change a
    value the directive never named.
    """
    tail = _block_tail(root)
    if tail is None or "-" in _header(text, tail):
        return
    if tail.end == len(text) and "\n" in text[tail.cstart:]:
        raise EditError(
            "the file ends inside a block scalar, with no line break after "
            "its last line, and adding a line below would change that "
            "value; end the file with a line break first"
        )


def _walk(root, segments, shown, text):
    """
    Follow a path for as long as it exists.

    Returns (node, trail, found): the deepest value reached, the (container,
    member) pairs it was reached through, and how many segments were
    followed. found == len(segments) means the whole path exists.
    """
    node = root
    trail = []
    for found, seg in enumerate(segments):
        member = _child(node, seg, shown(found), text)
        if member is None:
            return node, trail, found
        trail.append((node, member))
        node = member.value
    return node, trail, len(segments)


def _no_index(missing, found, shown, count):
    """Refuse the parts of a path that cannot be created: sequence indexes."""
    if not missing:
        return
    if isinstance(missing[0], int):
        raise EditError(
            f"{shown(found + 1)} is out of range: {shown(found)} has {count} "
            f"item{'' if count == 1 else 's'} (use ! APPEND to add one)"
        )
    if any(isinstance(seg, int) for seg in missing[1:]):
        raise EditError(
            f"{shown(found + 1)} does not exist, and the path below it "
            "cannot be created because it has a sequence index"
        )


def _verify(old, new, expected):
    """
    Read the result back before anyone writes it.

    In YAML the indentation is the structure, so a splice that is one column
    out does not make a broken file: it makes a valid file that says
    something else. Every directive is therefore applied twice, to the text
    and to a model of what the file says, and the edited text has to read
    back as exactly the edited model, in every document. Costs one more
    parse.
    """
    try:
        docs = _read(new)
    except _NoAnchor as e:
        if re.search(rf"&{re.escape(e.name)}(?![^\s,\[\]{{}}])", old):
            raise EditError(
                f"this would remove the anchor &{e.name}, which *{e.name} "
                "elsewhere in the file still points to"
            )
        raise EditError(
            f"the value uses *{e.name}, and the file has no anchor "
            f"&{e.name} for it to point to"
        )
    except EditError as e:
        problem = str(e)
    else:
        got = [_freeze(_model(doc.root)) for doc in docs]
        problem = None if got == expected else "the result reads differently"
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
