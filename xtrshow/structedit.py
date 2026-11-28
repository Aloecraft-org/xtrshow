#!/usr/bin/env python3

# ./xtrshow/structedit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
Structured edits behind xtrpatch's `! SET`, `! DEL` and `! APPEND`.

A search/replace hunk has to quote the text it changes, so it breaks when a
config file is formatted differently from what the patch author pictured.
These directives name a value by where it is in the document instead:

    ! SET .scripts.build = "tsc -p ."
    ! DEL /project/properties/skipTests
    ! APPEND .keywords = "cli"

This module only decides which format a file is in and hands the directive
to jsonedit or xmledit. Both splice the one span that changes and leave every
other byte alone; neither reserializes the document.

Standard library only, like the rest of xtrpatch. repatch.py imports this
module when a patch first uses one of the directives and not before.
"""
import os


class EditError(ValueError):
    """A directive that cannot be applied. The message is shown to the user."""


# Formats people will reasonably expect these directives to cover and that
# they do not, yet. Named so the failure says so, instead of the file being
# handed to the JSON reader and rejected as broken JSON.
_NOT_YET = {
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".ini": "INI",
    ".cfg": "INI",
}

_BOM = b"\xef\xbb\xbf"
# What a JSON document can open with, comments of the JSONC dialect included.
_JSON_OPENERS = b'{["-0123456789tfnNI/'


def detect_format(filepath, data):
    """
    "json" or "xml", from the file's first significant byte.

    Content rather than extension: package.json, .babelrc, composer.lock,
    pom.xml, *.csproj and *.svg are all one of the two, and no extension
    table keeps up with that list.
    """
    kind = _NOT_YET.get(os.path.splitext(filepath)[1].lower())
    if kind:
        raise EditError(
            f"{kind} files are not supported yet; "
            "SET, DEL and APPEND work on JSON and XML"
        )
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise EditError("UTF-16 files are not supported")
    head = data[len(_BOM):] if data.startswith(_BOM) else data
    head = head.lstrip()[:1]
    if head == b"<":
        return "xml"
    if head and head in _JSON_OPENERS:
        return "json"
    raise EditError(
        "SET, DEL and APPEND work on JSON and XML, and this file is neither"
    )


def edit(filepath, data, action, path, value=None):
    """
    Apply one directive to a file's bytes.

    `action` is "set", "del" or "append". Returns the new bytes, or None when
    the document already says what the directive asks for (the value is
    already set, already in the array, already gone). Raises EditError when
    the directive cannot be applied; nothing is ever returned half-edited.
    """
    fmt = detect_format(filepath, data)
    if fmt == "xml":
        from xtrshow import xmledit

        return xmledit.edit(data, action, path, value)

    from xtrshow import jsonedit

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise EditError(f"not valid UTF-8: {e}")
    new = jsonedit.edit(text, action, path, value)
    return None if new is None else new.encode("utf-8")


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
