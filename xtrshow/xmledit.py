#!/usr/bin/env python3

# ./xtrshow/xmledit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
Set, delete and append in an XML document without reserializing it.

ElementTree would do this in a dozen lines and write back a different file:
the declaration and doctype dropped, comments gone, attribute quotes
normalized, and every prefix of a namespaced document renamed to ns0. So the
parser here is expat, used for the one thing ElementTree hides: the byte
offset of every tag. An edit is a splice of the original bytes, and every
byte outside it stays as it was.

Paths are a small subset of XPath:

    /project/version                   an element, by name from the root
    //dependency                       an element anywhere
    /project/modules/module[2]         by position, counted from 1
    //dependency[artifactId='junit']   by the text of a child
    //server[@id='prod']               by an attribute
    //dep[group='a' and name='b']      by two tests at once
    //server[@id='prod']/@port         an attribute
    /project/*[last()]                 `*` is any element

Names are matched as they are written in the file, prefix and all. There is
no namespace resolution, so the root of a pom.xml is /project even though
it declares a default namespace, and an XSLT template is //xsl:template.

A path has to name exactly one element. One that matches several is refused
with the count, because a patch that quietly rewrites every <version> in a
build file is worse than one that asks to be more specific.
"""
import codecs
import re
import xml.parsers.expat as expat

from xtrshow.structedit import EditError

_SPACE = b" \t\r\n"
_BOM = b"\xef\xbb\xbf"
_NAME = r"[^\W\d][\w.:-]*"
_NAME_RE = re.compile(_NAME)
_PREDICATE_RE = re.compile(
    r"(@?" + _NAME + r"|text\(\)|\.)\s*(?:=\s*('[^']*'|\"[^\"]*\"))?"
)
# ` and ` between two tests, but not inside a quoted value.
_AND_RE = re.compile(r"""\s+and\s+(?=(?:[^'"]|'[^']*'|"[^"]*")*$)""")
_REST_OF_LINE_RE = re.compile(rb"[ \t]*\r?\n")
# A comment that finishes the line an element ends on. It is about that
# element, so a new sibling goes on the line after it.
_TRAILING_COMMENT_RE = re.compile(rb"[ \t]*<!--(?:(?!-->)[^\n])*-->[ \t]*(?=\r?\n)")
_BETWEEN_TAGS_RE = re.compile(r">\s+<")
_BLANK_LINE_RE = re.compile(rb"\n[ \t\r]*\n")


class _Attr:
    """One attribute: its decoded value, and where it sits in the start tag."""

    __slots__ = ("name", "value", "start", "value_start", "value_end", "quote")

    def __init__(self, name, value, start, value_start, value_end, quote):
        self.name = name
        self.value = value
        self.start = start
        self.value_start = value_start
        self.value_end = value_end
        self.quote = quote


class _Element:
    """
    One element and the byte offsets of its parts:

        <name a="1">content</name>
        ^start      ^tag_end   ^end
             ^name_end     ^content_end

    `empty` is the <name/> form, where the last three offsets coincide.
    `text` is the character data directly inside the element, in pieces.
    """

    __slots__ = (
        "name", "start", "name_end", "tag_end", "content_end", "end",
        "empty", "attrs", "children", "parent", "text",
    )

    def __init__(self, name, start, parent):
        self.name = name
        self.start = start
        self.parent = parent
        self.name_end = self.tag_end = self.content_end = self.end = start
        self.empty = False
        self.attrs = []
        self.children = []
        self.text = []


def _scan_tag(raw, el, values):
    """
    Find where a start tag ends and where each attribute sits in it.

    expat reports attribute names and values but not their positions, and
    only where the tag begins. It has already accepted the tag as
    well-formed, so this does not have to be careful about that.
    """
    i = el.start + 1
    while raw[i] not in b" \t\r\n/>":
        i += 1
    el.name_end = i
    for n in range(0, len(values) + 2, 2):
        while raw[i] in _SPACE:
            i += 1
        if raw[i] == 0x3E:  # >
            el.tag_end = i + 1
            return
        if raw[i] == 0x2F:  # />
            el.tag_end = i + 2
            el.empty = True
            return
        start = i
        while raw[i] not in b" \t\r\n=":
            i += 1
        i = raw.index(b"=", i) + 1
        while raw[i] in _SPACE:
            i += 1
        quote = raw[i:i + 1]
        end = raw.index(quote, i + 1)
        el.attrs.append(_Attr(values[n], values[n + 1], start, i + 1, end, quote))
        i = end + 1
    raise ValueError("more attributes in the tag than the parser reported")


def _parse(raw):
    """
    Read a document into (root holder, declared encoding).

    The holder is a nameless element whose only child is the root, so that
    a path's first step can be matched against the root like any other
    child. Raises expat.ExpatError when the document is not well-formed.
    """
    parser = expat.ParserCreate()
    parser.ordered_attributes = True
    # Leave out attributes a DTD supplies by default: they are not in the
    # tag, so there is nothing to locate.
    parser.specified_attributes = True
    holder = _Element(None, 0, None)
    stack = [holder]
    found = {"encoding": None}

    def start(name, values):
        at = parser.CurrentByteIndex
        if raw[at:at + 1] != b"<":
            # Inside the replacement text of an entity: the element has no
            # position of its own in the file.
            raise EditError("XML that builds elements out of entities is not supported")
        el = _Element(name, at, stack[-1])
        try:
            _scan_tag(raw, el, values)
        except (IndexError, ValueError):
            raise EditError(f"could not read the <{name}> tag")
        stack[-1].children.append(el)
        stack.append(el)

    def end(_name):
        el = stack.pop()
        if el.empty:
            el.content_end = el.end = el.tag_end
        else:
            el.content_end = parser.CurrentByteIndex
            el.end = raw.index(b">", el.content_end) + 1

    def declaration(_version, encoding, _standalone):
        found["encoding"] = encoding

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = lambda data: stack[-1].text.append(data)
    parser.XmlDeclHandler = declaration
    parser.Parse(raw, True)
    return holder, found["encoding"]


def _load(raw):
    try:
        holder, declared = _parse(raw)
    except expat.ExpatError as e:
        raise EditError(f"not well-formed XML: {e}")
    try:
        encoding = codecs.lookup(declared or "utf-8").name
    except LookupError:
        raise EditError(f"unknown encoding `{declared}`")
    if encoding.startswith(("utf-16", "utf-32")):
        # The offsets above are bytes, and the tag scanner reads ASCII.
        raise EditError(f"{declared} XML is not supported")
    return holder, encoding


# --- paths -----------------------------------------------------------------


class _Step:
    """One `/name[...]` of a path. `end` is where it stops in the path text."""

    __slots__ = ("name", "deep", "tests", "end")

    def __init__(self, name, deep, tests, end):
        self.name = name
        self.deep = deep
        self.tests = tests
        self.end = end


def parse_path(path):
    """
    Read a path into (steps, attribute name or None, the path as matched).

    A final `/@name` selects an attribute. A final `/text()` is accepted and
    means the element itself, since SET on an element sets its text anyway.
    """
    s = path.strip()

    def bad(why):
        return EditError(
            f"bad path `{path}`: {why} "
            "(XML paths look like /project/items/item[@id='a']/name)"
        )

    if not s.startswith("/"):
        raise bad("it has to start with `/`")
    steps, attr = [], None
    i, n = 0, len(s)
    while i < n:
        deep = s.startswith("//", i)
        if not deep and s[i] != "/":
            raise bad(f"unexpected `{s[i]}`")
        i += 2 if deep else 1
        if s.startswith("@", i):
            match = _NAME_RE.match(s, i + 1)
            if deep or not steps or not match or match.end() != n:
                raise bad("`@name` has to be the last step, after an element")
            attr = match.group()
            break
        if s.startswith("text()", i):
            if deep or not steps or i + 6 != n:
                raise bad("`text()` has to be the last step, after an element")
            break
        if s.startswith("*", i):
            name, i = "*", i + 1
        else:
            match = _NAME_RE.match(s, i)
            if not match:
                raise bad("expected an element name")
            name, i = match.group(), match.end()
        tests = []
        while s.startswith("[", i):
            found, i = _parse_tests(s, i, bad)
            tests.extend(found)
        steps.append(_Step(name, deep, tests, i))
    if not steps:
        raise bad("it names no element")
    return steps, attr, s


def _parse_tests(s, i, bad):
    """
    Read one `[...]` starting at s[i]. Returns (tests, index after it).

    `[a='1' and b='2']` is two tests, the same two `[a='1'][b='2']` is.
    """
    end, quote = i + 1, None
    while end < len(s) and (quote or s[end] != "]"):
        if quote:
            quote = None if s[end] == quote else quote
        elif s[end] in "'\"":
            quote = s[end]
        end += 1
    if end >= len(s):
        raise bad("unclosed `[`")
    body = s[i + 1:end].strip()
    if body.isdigit():
        if int(body) < 1:
            raise bad("positions are counted from 1")
        return [("position", int(body))], end + 1
    if body == "last()":
        return [("last",)], end + 1
    tests = []
    for part in _AND_RE.split(body):
        match = _PREDICATE_RE.fullmatch(part.strip())
        if not match:
            raise bad(f"cannot read `[{body}]`")
        subject, literal = match.groups()
        value = None if literal is None else literal[1:-1]
        if subject in (".", "text()"):
            if value is None:
                raise bad(f"`[{body}]` needs `= 'text'`")
            tests.append(("text", value))
        elif subject.startswith("@"):
            tests.append(("attr", subject[1:], value))
        else:
            tests.append(("child", subject, value))
    return tests, end + 1


def _own_text(el):
    """An element's own text, for comparing: without the space around it."""
    return "".join(el.text).strip()


def _passes(el, test, position, count):
    kind = test[0]
    if kind == "position":
        return position == test[1]
    if kind == "last":
        return position == count
    if kind == "text":
        return _own_text(el) == test[1]
    if kind == "attr":
        return any(
            a.name == test[1] and test[2] in (None, a.value) for a in el.attrs
        )
    return any(
        c.name == test[1] and test[2] in (None, _own_text(c)) for c in el.children
    )


def _select(contexts, step):
    """Every element one step away from any of `contexts`, each one once."""
    out, seen = [], set()
    for context in contexts:
        families = [context]
        if step.deep:
            # `//name` is a child of the context or of anything under it.
            # Positions count among siblings, as XPath has it: `//item[1]`
            # is the first item of each parent, not the first in the file.
            pending = list(reversed(context.children))
            while pending:
                el = pending.pop()
                families.append(el)
                pending.extend(reversed(el.children))
        for family in families:
            found = [c for c in family.children if step.name in ("*", c.name)]
            for test in step.tests:
                count = len(found)
                found = [
                    el
                    for position, el in enumerate(found, 1)
                    if _passes(el, test, position, count)
                ]
            for el in found:
                if id(el) not in seen:
                    seen.add(id(el))
                    out.append(el)
    return out


def _resolve(holder, steps):
    """
    Follow a path for as long as it matches something.

    Returns (elements, depth): what the last step that matched selected, and
    how many steps that was. depth == len(steps) means the path exists.
    """
    current = [holder]
    for depth, step in enumerate(steps):
        found = _select(current, step)
        if not found:
            return current, depth
        current = found
    return current, len(steps)


# --- layout ----------------------------------------------------------------


def _line_start(raw, pos):
    return raw.rfind(b"\n", 0, pos) + 1


def _line_indent(raw, pos):
    """The leading whitespace of the line `pos` is on."""
    start = _line_start(raw, pos)
    if raw.startswith(_BOM, start):
        start += len(_BOM)
    end = start
    while end < pos and raw[end] in b" \t":
        end += 1
    return raw[start:end]


def _starts_line(raw, pos):
    """True when only indentation comes before `pos` on its line."""
    return raw[_line_start(raw, pos):pos].strip(b" \t" + _BOM) == b""


def _indent_unit(raw, holder):
    """One level of indentation, read off the first element that shows it."""
    pending = list(holder.children)
    while pending:
        el = pending.pop()
        if not el.children:
            continue
        first = el.children[0]
        if b"\n" in raw[el.start:first.start] and _starts_line(raw, first.start):
            outer = _line_indent(raw, el.start)
            inner = _line_indent(raw, first.start)
            if inner.startswith(outer) and len(inner) > len(outer):
                return inner[len(outer):]
        pending.extend(reversed(el.children))
    return b"  "


class _Style:
    """How the document is laid out, so additions can match it."""

    __slots__ = ("nl", "unit", "encoding")

    def __init__(self, raw, holder, encoding):
        self.nl = b"\r\n" if b"\r\n" in raw else b"\n"
        self.unit = _indent_unit(raw, holder)
        self.encoding = encoding

    def encode(self, text):
        # A character the file's encoding lacks becomes a &#N; reference,
        # which means the same thing to every XML reader.
        return text.encode(self.encoding, "xmlcharrefreplace")


def _splice(raw, edits):
    """Apply (start, end, replacement) edits, which must not overlap."""
    for start, end, new in sorted(edits, reverse=True):
        raw = raw[:start] + new + raw[end:]
    return raw


def _escape_text(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attr(text, quote):
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace("\t", "&#9;")
    if quote == b"'":
        return text.replace("'", "&apos;")
    return text.replace('"', "&quot;")


def _unquote(value):
    """
    The text a directive's value stands for.

    Bare text is taken as written. A matching pair of quotes around it is
    dropped, which is how to write text with leading or trailing spaces, or
    none at all, and what anyone carrying the habit over from JSON types.
    """
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _open_tags(raw, el):
    """Start and end tag for `el`, written out in full if it is <name/>."""
    if not el.empty:
        return raw[el.start:el.tag_end], raw[el.content_end:el.end]
    name = raw[el.start + 1:el.name_end]
    return raw[el.start:el.tag_end - 2].rstrip() + b">", b"</" + name + b">"


def _has_loose_content(src, el):
    """True when `el` holds anything besides child elements and whitespace."""
    pos = el.tag_end
    for child in el.children:
        if src[pos:child.start].strip():
            return True
        pos = child.end
    return bool(src[pos:el.content_end].strip())


def _render(src, el, indent, style):
    """
    One element of a directive's value, laid out like the document.

    A directive is one line, so `<a><b>1</b><c>2</c></a>` is how a nested
    element has to be written. An element that holds only other elements is
    opened up, one child per line. Anything with text of its own is copied
    as written, since whitespace there is content.
    """
    if not el.children or _has_loose_content(src, el):
        return src[el.start:el.end]
    inner = indent + style.unit
    out = src[el.start:el.tag_end]
    for child in el.children:
        out += style.nl + inner + _render(src, child, inner, style)
    return out + style.nl + indent + src[el.content_end:el.end]


def _normal(markup):
    """Markup with the whitespace between tags removed, for comparing."""
    return _BETWEEN_TAGS_RE.sub("><", markup.strip())


def _parse_fragment(value):
    """A directive's XML value as (utf-8 source, wrapper element)."""
    text = (value or "").strip()
    if not text:
        raise EditError("expected XML after `=`, like <item>text</item>")
    src = ("<x>" + text + "</x>").encode("utf-8")
    try:
        holder, _encoding = _parse(src)
    except expat.ExpatError as e:
        raise EditError(
            f"the value has to be well-formed XML ({expat.ErrorString(e.code)}): "
            f"`{text}`"
        )
    return src, holder.children[0]


def _append(raw, parent, src, wrapper, style, skip_existing):
    """
    Edits that add a fragment as the last content of `parent`, or None when
    `skip_existing` is set and the document already has all of it.
    """

    def transcode(piece):
        return style.encode(piece.decode("utf-8"))

    def into(body):
        """Put `body` in place of the parent's content."""
        if parent.empty:
            opener, closer = _open_tags(raw, parent)
            return [(parent.start, parent.end, opener + body + closer)]
        return [(parent.tag_end, parent.content_end, body)]

    content = raw[parent.tag_end:parent.content_end]
    elements = wrapper.children
    if not elements or _has_loose_content(src, wrapper):
        # Text, or text mixed with elements: whitespace is content here, so
        # it goes in exactly as written, right before the end tag.
        piece = transcode(src[wrapper.tag_end:wrapper.content_end])
        if skip_existing:
            have = content.decode(style.encoding, "replace")
            if _normal(piece.decode(style.encoding, "replace")) in _normal(have):
                return None
        return into(content + piece)

    if skip_existing:
        have = {
            _normal(raw[c.start:c.end].decode(style.encoding, "replace"))
            for c in parent.children
        }
        elements = [
            el
            for el in elements
            if _normal(src[el.start:el.end].decode("utf-8")) not in have
        ]
        if not elements:
            return None

    if parent.children:
        last = parent.children[-1]
        if _starts_line(raw, last.start):
            # One child per line: the new ones copy the last one's indent.
            indent = _line_indent(raw, last.start)
            at = last.end
            comment = _TRAILING_COMMENT_RE.match(raw, at)
            if comment and comment.end() < parent.content_end:
                at = comment.end()
            new = b"".join(
                style.nl + indent + transcode(_render(src, el, indent, style))
                for el in elements
            )
            # A parent that sets its children apart with blank lines (a
            # .csproj, the sections of a pom.xml) gets one before the new
            # child as well. The last child shows which kind this is.
            if len(parent.children) > 1:
                before = parent.children[-2].end
            else:
                before = parent.tag_end
            if _BLANK_LINE_RE.search(raw, before, last.start):
                new = style.nl + new
            return [(at, at, new)]
        at = parent.content_end
        return [(at, at, b"".join(transcode(src[el.start:el.end]) for el in elements))]

    if _starts_line(raw, parent.start):
        base = _line_indent(raw, parent.start)
        inner = base + style.unit
        body = b"".join(
            style.nl + inner + transcode(_render(src, el, inner, style))
            for el in elements
        )
        if content.strip() == b"":
            # An empty element on its own line becomes a block.
            return into(body + style.nl + base)
        if b"\n" in content and not "".join(parent.text).strip():
            # A block that holds only a comment so far ("none yet"): the
            # comment stays, and the new elements go under it.
            kept = content.rstrip()
            closing = content[len(kept):]
            if b"\n" not in closing:
                closing = style.nl + base
            return into(kept + body + closing)
    return into(content + b"".join(transcode(src[el.start:el.end]) for el in elements))


def _delete_element(raw, el):
    if _starts_line(raw, el.start):
        # The element has its lines to itself, give or take a comment about
        # it at the end of the last one: take the lines.
        comment = _TRAILING_COMMENT_RE.match(raw, el.end)
        rest = _REST_OF_LINE_RE.match(raw, comment.end() if comment else el.end)
        if rest:
            start, end = _line_start(raw, el.start), rest.end()
            return [(*_with_spare_blank_line(raw, el, start, end), b"")]
    return [(el.start, el.end, b"")]


def _with_spare_blank_line(raw, el, start, end):
    """
    Widen the lines [start, end) of an element being deleted by one blank
    line, when a blank line next to it only set it apart from a neighbour.

    Without this, deleting one section of a file that separates its sections
    with blank lines leaves two blank lines where it was, and deleting the
    last one leaves a blank line dangling before the end tag.
    """
    parent = el.parent
    above = _line_start(raw, start - 1) if start else start
    below = raw.find(b"\n", end) + 1
    blank_above = above < start and raw[above:start].strip() == b""
    blank_below = end < below and raw[end:below].strip() == b""
    if parent is None or parent.parent is None:
        # The root element: what is around it is the prolog, not a parent.
        opens = closes = False
    else:
        # Nothing but the line break between this element and its parent's
        # start tag, or nothing but indentation before the end tag.
        opens = raw[parent.tag_end:start].strip() == b""
        closes = raw[end:parent.content_end].strip() == b""
    if blank_above and (blank_below or closes):
        return above, end
    if blank_below and opens:
        return start, below
    return start, end


def _in_order(holder):
    """Every element, in the order their start tags appear."""
    out = []
    pending = list(reversed(holder.children))
    while pending:
        el = pending.pop()
        out.append(el)
        pending.extend(reversed(el.children))
    return out


def _find_attr(el, name):
    for attr in el.attrs:
        if attr.name == name:
            return attr
    return None


# --- the three directives --------------------------------------------------


def edit(raw, action, path, value=None):
    """
    Apply one directive to an XML document's bytes.

    Returns the new bytes, or None when the document already says what the
    directive asks for. Raises EditError when it cannot be applied.
    """
    holder, encoding = _load(raw)
    steps, attr, shown = parse_path(path)
    style = _Style(raw, holder, encoding)
    found, depth = _resolve(holder, steps)
    exists = depth == len(steps)

    if exists and len(found) > 1:
        raise EditError(
            f"{shown} matches {len(found)} elements; pick one with a position "
            "like [1] or a test like [name='x']"
        )
    target = found[0] if exists else None

    if action == "del":
        if not exists:
            return None
        if attr:
            have = _find_attr(target, attr)
            if have is None:
                return None
            start = have.start
            while raw[start - 1] in _SPACE:
                start -= 1
            edits = [(start, have.value_end + 1, b"")]
        elif target.parent is holder:
            raise EditError(f"<{target.name}> is the root element; use ! DELETE FILE")
        else:
            edits = _delete_element(raw, target)
        return _verified(raw, edits)

    if action == "append" and attr:
        raise EditError("APPEND adds to an element, and this path names an attribute")

    order = _in_order(holder)
    if not exists:
        edits = _create(raw, holder, found, depth, steps, attr, shown, action, value, style)
        made = [step.name for step in steps[depth:]]
        text = None if action == "append" else _unquote(value)
        return _verified(raw, edits, order.index(found[0]), made=made, text=text)

    if action == "append":
        src, wrapper = _parse_fragment(value)
        edits = _append(raw, target, src, wrapper, style, skip_existing=True)
        if edits is None:
            return None
        return _verified(raw, edits)

    text = _unquote(value)
    if attr:
        have = _find_attr(target, attr)
        if have is not None:
            if have.value == text:
                return None
            new = style.encode(_escape_attr(text, have.quote))
            edits = [(have.value_start, have.value_end, new)]
        else:
            # After the last attribute, written the way that one is: same
            # quotes, and on a line of its own if the tag gives each one a line.
            at, lead, quote = target.name_end, b" ", b'"'
            if target.attrs:
                last = target.attrs[-1]
                at, quote = last.value_end + 1, last.quote
                if _starts_line(raw, last.start):
                    lead = style.nl + _line_indent(raw, last.start)
            value_text = style.encode(_escape_attr(text, quote))
            new = lead + style.encode(attr) + b"=" + quote + value_text + quote
            edits = [(at, at, new)]
    else:
        if target.children:
            raise EditError(
                f"{shown} has child elements, and SET replaces an element's "
                "text; name one of the children, or use a search/replace block"
            )
        if "".join(target.text) == text:
            return None
        opener, closer = _open_tags(raw, target)
        new = opener + style.encode(_escape_text(text)) + closer
        edits = [(target.start, target.end, new)]
    return _verified(raw, edits, order.index(target), attr=attr, text=text)


def _create(raw, holder, found, depth, steps, attr, shown, action, value, style):
    """
    Edits for a SET or APPEND whose path stops short of an existing element:
    the missing elements are added under the deepest one that is there.
    """
    reached = shown[:steps[depth].end]
    if depth == 0:
        root = holder.children[0].name
        raise EditError(f"{reached} does not exist: the root element is <{root}>")
    if len(found) > 1:
        raise EditError(
            f"{reached} does not exist, and {shown[:steps[depth - 1].end]} "
            f"matches {len(found)} elements, so there is no one place to add it"
        )
    missing = steps[depth:]
    if attr or any(s.deep or s.tests or s.name == "*" for s in missing):
        raise EditError(f"{reached} does not exist")
    if action == "append":
        fragment = (value or "").strip()
        _parse_fragment(fragment)  # Refuse a bad value before wrapping it.
    else:
        fragment = _escape_text(_unquote(value))
    for step in reversed(missing):
        fragment = f"<{step.name}>{fragment}</{step.name}>"
    src, wrapper = _parse_fragment(fragment)
    return _append(raw, found[0], src, wrapper, style, skip_existing=False)


def _verified(raw, edits, index=None, made=(), attr=None, text=None):
    """
    Splice, then read the result back before anyone writes it.

    The edit was computed from byte offsets. If one of them is ever wrong
    the damage is a corrupted file, so the result has to parse, and after a
    SET the element has to hold the value. Costs one more parse.

    The element is found again by its place in document order (`index`),
    not by its path: `//dep[version='1.0']/version` stops matching the
    moment the SET it names has worked. `made` names elements the edit
    created, each the last child of the one before, under that element.
    """
    new = _splice(raw, edits)
    problem = None
    try:
        holder, _encoding = _parse(new)
    except (expat.ExpatError, EditError) as e:
        problem = str(e)
    else:
        if index is not None:
            el = _in_order(holder)[index]
            for name in made:
                el = el.children[-1] if el.children else None
                if el is None or el.name != name:
                    problem = f"<{name}> is not where it was added"
                    break
            if problem or text is None:
                pass
            elif attr:
                have = _find_attr(el, attr)
                if have is None or have.value != text:
                    problem = "the attribute does not hold the value"
            elif "".join(el.text) != text:
                problem = "the element does not hold the text"
    if problem:
        raise EditError(
            f"internal error, nothing was changed ({problem}). "
            "Please report this, and use a search/replace block meanwhile"
        )
    return new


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
