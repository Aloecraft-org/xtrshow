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
to jsonedit, xmledit or yamledit. Each splices the one span that changes and
leaves every other byte alone; none reserializes the document.

JSON and XML are standard library only, like the rest of xtrpatch. YAML is
the exception: nothing in the standard library reads it, so yamledit needs
ruamel.yaml, which the `xtrshow[yaml]` extra installs. repatch.py imports
this module when a patch first uses one of the directives and not before,
and this module imports an editor only when a file of its format comes up.
"""
import os


class EditError(ValueError):
    """A directive that cannot be applied. The message is shown to the user."""


# Formats people will reasonably expect these directives to cover and that
# they do not, yet. Named so the failure says so, instead of the file being
# handed to the JSON reader and rejected as broken JSON.
_NOT_YET = {
    ".toml": "TOML",
    ".ini": "INI",
    ".cfg": "INI",
}

# YAML has no first byte to recognize it by: `name: x` could open a file in
# any format. So it goes by name, plus the `---` that opens many YAML files.
_YAML_EXTENSIONS = (".yaml", ".yml")
_YAML_NAMES = (".clang-format", ".clang-tidy", ".yamllint")

_BOM = b"\xef\xbb\xbf"
# What a JSON document can open with, comments of the JSONC dialect included.
_JSON_OPENERS = b'{["-0123456789tfnNI/'


def detect_format(filepath, data):
    """
    "json", "xml" or "yaml".

    JSON and XML go by the file's first significant byte rather than its
    extension: package.json, .babelrc, composer.lock, pom.xml, *.csproj and
    *.svg are all one of the two, and no extension table keeps up with that
    list. YAML goes by the file's name.
    """
    name = os.path.basename(filepath).lower()
    extension = os.path.splitext(name)[1]
    kind = _NOT_YET.get(extension)
    if kind:
        raise EditError(
            f"{kind} files are not supported yet; "
            "SET, DEL and APPEND work on JSON, XML and YAML"
        )
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise EditError("UTF-16 files are not supported")
    if extension in _YAML_EXTENSIONS or name in _YAML_NAMES:
        return "yaml"
    head = data[len(_BOM):] if data.startswith(_BOM) else data
    head = head.lstrip()
    if head[:1] == b"<":
        return "xml"
    if head[:3] == b"---" or head[:5] == b"%YAML":
        return "yaml"
    if head[:1] and head[:1] in _JSON_OPENERS:
        return "json"
    raise EditError(
        "SET, DEL and APPEND work on JSON, XML and YAML, and this file "
        "does not look like any of them (a YAML file is known by its "
        ".yaml or .yml name)"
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

    if fmt == "yaml":
        from xtrshow import yamledit as editor
    else:
        from xtrshow import jsonedit as editor

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise EditError(f"not valid UTF-8: {e}")
    new = editor.edit(text, action, path, value)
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
