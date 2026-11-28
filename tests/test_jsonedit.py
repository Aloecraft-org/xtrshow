# ./tests/test_jsonedit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""jsonedit: set, delete and append in JSON text, touching nothing else."""
import copy
import json
import random
import re

import pytest

from xtrshow import jsonedit
from xtrshow.jsonedit import edit, parse_path
from xtrshow.structedit import EditError

PACKAGE = """{
  "name": "demo",
  "version": "1.0.0",
  "keywords": ["a", "b"],
  "files": [],
  "scripts": {
    "build": "tsc",
    "test": "jest"
  },
  "matrix": [
    [1, 2],
    [3, 4]
  ],
  "nested": {}
}
"""

TSCONFIG = """{
  // Compiler options
  "compilerOptions": {
    "target": "es2019", // keep in sync with .browserslistrc
    "strict": true, /* always */
    "lib": ["dom", "es2019",],
  },
  "include": [
    "src", // sources
    "test" // tests
  ],
  "exclude": [
    // nothing yet
  ]
}
"""


def error(text, action, path, value=None):
    with pytest.raises(EditError) as caught:
        edit(text, action, path, value)
    return str(caught.value)


# --- paths ---------------------------------------------------------------


@pytest.mark.parametrize(
    "path, segments",
    [
        (".", []),
        (".a", ["a"]),
        (".a.b", ["a", "b"]),
        (".a[0]", ["a", 0]),
        (".a[-1].b", ["a", -1, "b"]),
        (".[0]", [0]),
        ("[0][1]", [0, 1]),
        ('.["odd key"]', ["odd key"]),
        ('.a["b.c"]', ["a", "b.c"]),
        ('."quoted".x', ["quoted", "x"]),
        (".a['single']", ["a", "single"]),
        (".left-pad", ["left-pad"]),
        (".$schema", ["$schema"]),
        (".0", ["0"]),
        (".a[ 2 ]", ["a", 2]),
        ('.a["esc\\"aped"]', ["a", 'esc"aped']),
        ("$.a.b", ["a", "b"]),
        ("$", []),
        ("  .a  ", ["a"]),
    ],
)
def test_parse_path(path, segments):
    assert parse_path(path) == segments


@pytest.mark.parametrize(
    "path",
    ["", "a", "a.b", "/a/b", ".a.", "..a", ".a[", ".a[x]", ".a[0", '.a["x', ".a b", ".a]"],
)
def test_bad_path_is_refused_with_an_example(path):
    with pytest.raises(EditError) as caught:
        parse_path(path)
    assert "JSON paths look like .name.items[0]" in str(caught.value)


def test_index_and_key_are_not_interchangeable():
    assert "is an array, not an object" in error('{"a": [1]}', "set", '.a["0"]', "2")
    assert "is an object, not an array" in error('{"a": {"0": 1}}', "set", ".a[0]", "2")


# --- SET: an existing value ----------------------------------------------


def test_set_changes_only_the_value():
    out = edit(PACKAGE, "set", ".version", '"1.1.0"')
    assert out == PACKAGE.replace('"1.0.0"', '"1.1.0"')


def test_set_of_the_same_value_is_a_no_op():
    assert edit(PACKAGE, "set", ".version", '"1.0.0"') is None
    assert edit(PACKAGE, "set", ".keywords", '[ "a","b" ]') is None
    assert edit(PACKAGE, "set", ".scripts", '{"test": "jest", "build": "tsc"}') is None


def test_set_keeps_the_scalar_as_its_author_spelled_it():
    doc = '{"n": 1, "s": "x"}'
    assert edit(doc, "set", ".n", "1.10") == '{"n": 1.10, "s": "x"}'
    assert edit(doc, "set", ".n", "1e3") == '{"n": 1e3, "s": "x"}'
    assert edit(doc, "set", ".s", '"caf\\u00e9"') == '{"n": 1, "s": "caf\\u00e9"}'
    assert edit(doc, "set", ".s", '"café"') == '{"n": 1, "s": "café"}'


def test_one_and_one_point_zero_are_different_requests():
    assert edit('{"n": 1}', "set", ".n", "1.0") == '{"n": 1.0}'
    assert edit('{"n": true}', "set", ".n", "1") == '{"n": 1}'


def test_set_changes_the_type():
    assert edit('{"a": "x"}', "set", ".a", "null") == '{"a": null}'
    assert edit('{"a": [1, 2]}', "set", ".a", "false") == '{"a": false}'


def test_set_array_element_by_index():
    assert edit(PACKAGE, "set", ".keywords[1]", '"B"') == PACKAGE.replace(
        '["a", "b"]', '["a", "B"]'
    )
    assert edit(PACKAGE, "set", ".keywords[-2]", '"A"') == PACKAGE.replace(
        '["a", "b"]', '["A", "b"]'
    )
    assert edit(PACKAGE, "set", ".matrix[1][0]", "9") == PACKAGE.replace(
        "[3, 4]", "[9, 4]"
    )


def test_set_an_inline_container_stays_inline():
    out = edit(PACKAGE, "set", ".keywords", '["x","y","z"]')
    assert out == PACKAGE.replace('["a", "b"]', '["x", "y", "z"]')


def test_set_a_multiline_container_stays_multiline():
    out = edit(PACKAGE, "set", ".scripts", '{"lint": "eslint", "deep": [1, {"k": null}]}')
    assert out == PACKAGE.replace(
        '''  "scripts": {
    "build": "tsc",
    "test": "jest"
  },''',
        '''  "scripts": {
    "lint": "eslint",
    "deep": [
      1,
      {
        "k": null
      }
    ]
  },''',
    )


def test_set_a_container_over_an_empty_one_follows_the_file():
    out = edit(PACKAGE, "set", ".files", '["dist", "lib"]')
    assert out == PACKAGE.replace(
        '"files": [],', '"files": [\n    "dist",\n    "lib"\n  ],'
    )


def test_set_the_whole_document():
    assert edit('{"a": 1}\n', "set", ".", "[1, 2]") == "[1, 2]\n"
    assert edit("7\n", "set", ".", '"x"') == '"x"\n'


def test_the_last_of_two_equal_keys_is_the_one_edited():
    assert edit('{"a": 1, "a": 2}', "set", ".a", "3") == '{"a": 1, "a": 3}'


# --- SET: something that is not there yet ---------------------------------


def test_set_adds_a_key_at_the_end_of_its_object():
    out = edit(PACKAGE, "set", ".scripts.lint", '"eslint ."')
    assert out == PACKAGE.replace(
        '    "test": "jest"\n', '    "test": "jest",\n    "lint": "eslint ."\n'
    )


def test_set_adds_a_top_level_key():
    out = edit(PACKAGE, "set", ".license", '"MIT"')
    assert out == PACKAGE.replace('"nested": {}\n', '"nested": {},\n  "license": "MIT"\n')


def test_set_creates_the_objects_on_the_way():
    out = edit(PACKAGE, "set", ".a.b.c", "1")
    assert out == PACKAGE.replace(
        '"nested": {}\n',
        '"nested": {},\n  "a": {\n    "b": {\n      "c": 1\n    }\n  }\n',
    )


def test_set_into_an_empty_object():
    out = edit(PACKAGE, "set", ".nested.x", "true")
    assert out == PACKAGE.replace('"nested": {}', '"nested": {\n    "x": true\n  }')


def test_set_a_key_that_needs_quoting():
    out = edit('{"deps": {}}', "set", '.deps["@types/node"]', '"^20"')
    assert out == '{"deps": {"@types/node": "^20"}}'


def test_set_into_an_empty_document():
    assert edit("{}", "set", ".a", "1") == '{\n  "a": 1\n}'
    assert edit("{}\n", "set", ".a.b", "[]") == '{\n  "a": {\n    "b": []\n  }\n}\n'


def test_set_cannot_reach_past_the_end_of_an_array():
    message = error(PACKAGE, "set", ".keywords[5]", '"x"')
    assert ".keywords[5] is out of range" in message
    assert ".keywords has 2 items" in message and "! APPEND" in message


def test_set_cannot_create_an_array_index():
    assert "has an array index" in error(PACKAGE, "set", ".new.list[0]", "1")


def test_set_through_a_scalar_is_refused():
    assert ".name is a string, not an object" in error(PACKAGE, "set", ".name.first", "1")
    assert "is true, not an object" in error('{"a": true}', "set", ".a.b", "1")


@pytest.mark.parametrize("value", ["", "  ", "1.2.3", "bare", "'single'", "{", "[1,", "1 2"])
def test_value_has_to_be_json(value):
    message = error(PACKAGE, "set", ".version", value)
    assert "JSON" in message


# --- layout of what gets added -------------------------------------------


def test_minified_stays_minified():
    doc = '{"a":1,"b":[1,2],"c":{}}'
    assert edit(doc, "set", ".d", '{"x": [1, 2]}') == '{"a":1,"b":[1,2],"c":{},"d":{"x":[1,2]}}'
    assert edit(doc, "append", ".b", "3") == '{"a":1,"b":[1,2,3],"c":{}}'
    assert edit(doc, "set", ".c.z", "3") == '{"a":1,"b":[1,2],"c":{"z":3}}'


def test_single_line_with_spaces_keeps_its_spaces():
    doc = '{ "a": 1, "b": [1, 2] }'
    assert edit(doc, "set", ".c", "3") == '{ "a": 1, "b": [1, 2], "c": 3 }'
    assert edit(doc, "append", ".b", "3") == '{ "a": 1, "b": [1, 2, 3] }'


@pytest.mark.parametrize("unit", ["  ", "    ", "\t"])
def test_new_entries_use_the_files_indentation(unit):
    doc = "{\n%s\"a\": {\n%s%s\"b\": 1\n%s}\n}\n" % (unit, unit, unit, unit)
    out = edit(doc, "set", ".c", '{"d": 2}')
    assert out == doc.replace(
        "%s}\n}" % unit, '%s},\n%s"c": {\n%s%s"d": 2\n%s}\n}' % ((unit,) * 5)
    )


def test_crlf_files_get_crlf_additions():
    doc = '{\r\n  "a": 1\r\n}\r\n'
    out = edit(doc, "set", ".b", '{"c": 2}')
    assert out == '{\r\n  "a": 1,\r\n  "b": {\r\n    "c": 2\r\n  }\r\n}\r\n'
    assert edit(out, "del", ".b") == doc


def test_a_byte_order_mark_is_left_in_place():
    doc = '﻿{"a": 1}'
    assert edit(doc, "set", ".a", "2") == '﻿{"a": 2}'


def test_the_colon_style_of_the_last_entry_is_copied():
    doc = '{\n  "a" : 1\n}\n'
    assert edit(doc, "set", ".b", "2") == '{\n  "a" : 1,\n  "b" : 2\n}\n'


# --- APPEND --------------------------------------------------------------


def test_append_to_an_inline_array():
    out = edit(PACKAGE, "append", ".keywords", '"c"')
    assert out == PACKAGE.replace('["a", "b"]', '["a", "b", "c"]')


def test_append_to_a_multiline_array_copies_the_last_entry():
    out = edit(PACKAGE, "append", ".matrix", "[5,6]")
    assert out == PACKAGE.replace("    [3, 4]\n", "    [3, 4],\n    [5, 6]\n")


def test_a_new_entry_is_opened_up_unless_its_neighbour_is_its_kind_and_inline():
    doc = '{\n  "name": "x",\n  "keywords": ["a", "b"]\n}\n'
    assert edit(doc, "set", ".files", '["dist"]') == doc.replace(
        '"b"]\n', '"b"],\n  "files": ["dist"]\n'
    )
    assert edit(doc, "set", ".scripts", '{"build": "tsc"}') == doc.replace(
        '"b"]\n', '"b"],\n  "scripts": {\n    "build": "tsc"\n  }\n'
    )


def test_append_to_an_empty_array():
    out = edit(PACKAGE, "append", ".files", '"dist"')
    assert out == PACKAGE.replace('"files": []', '"files": [\n    "dist"\n  ]')


def test_append_creates_the_array():
    out = edit('{"a": 1}', "append", ".tags", '"x"')
    assert out == '{"a": 1, "tags": ["x"]}'


def test_append_to_the_document():
    assert edit("[1, 2]", "append", ".", "3") == "[1, 2, 3]"


def test_append_of_a_value_already_there_is_a_no_op():
    assert edit(PACKAGE, "append", ".keywords", '"a"') is None
    assert edit(PACKAGE, "append", ".matrix", "[ 1,2 ]") is None


def test_append_twice_adds_once():
    once = edit(PACKAGE, "append", ".keywords", '"c"')
    assert edit(once, "append", ".keywords", '"c"') is None


def test_append_needs_an_array():
    assert ".scripts is an object, not an array" in error(PACKAGE, "append", ".scripts", "1")
    assert ".name is a string, not an array" in error(PACKAGE, "append", ".name", "1")


# --- DEL -----------------------------------------------------------------


def test_del_takes_the_whole_line():
    out = edit(PACKAGE, "del", ".version")
    assert out == PACKAGE.replace('  "version": "1.0.0",\n', "")


def test_del_of_a_multiline_value_takes_all_its_lines():
    out = edit(PACKAGE, "del", ".scripts")
    assert out == PACKAGE.replace(
        '  "scripts": {\n    "build": "tsc",\n    "test": "jest"\n  },\n', ""
    )


def test_del_of_the_last_entry_takes_the_comma_before_it():
    out = edit(PACKAGE, "del", ".nested")
    assert out == PACKAGE.replace("  ],\n  \"nested\": {}\n", "  ]\n")
    out = edit(PACKAGE, "del", ".scripts.test")
    assert out == PACKAGE.replace('"tsc",\n    "test": "jest"\n', '"tsc"\n')


@pytest.mark.parametrize(
    "path, after",
    [
        (".a[0]", '{"a": [2, 3]}'),
        (".a[1]", '{"a": [1, 3]}'),
        (".a[2]", '{"a": [1, 2]}'),
        (".a[-1]", '{"a": [1, 2]}'),
    ],
)
def test_del_from_an_inline_array(path, after):
    assert edit('{"a": [1, 2, 3]}', "del", path) == after


def test_del_of_the_only_entry_leaves_an_empty_container():
    assert edit('{"a": 1}', "del", ".a") == "{}"
    assert edit('{\n  "a": 1\n}\n', "del", ".a") == "{}\n"
    assert edit('{"a": [ 1 ]}', "del", ".a[0]") == '{"a": []}'


def test_del_of_something_absent_is_a_no_op():
    assert edit(PACKAGE, "del", ".nope") is None
    assert edit(PACKAGE, "del", ".nope.deeper[3]") is None
    assert edit(PACKAGE, "del", ".keywords[7]") is None


def test_del_through_a_scalar_is_refused():
    assert ".name is a string, not an object" in error(PACKAGE, "del", ".name.x")


def test_del_of_the_document_is_refused():
    assert "! DELETE FILE" in error(PACKAGE, "del", ".")


def test_del_in_comma_first_layout():
    doc = '{\n    "a": 1\n  , "b": 2\n  , "c": 3\n}\n'
    assert edit(doc, "del", ".b") == '{\n    "a": 1\n  , "c": 3\n}\n'
    assert edit(doc, "del", ".c") == '{\n    "a": 1\n  , "b": 2\n}\n'


# --- JSON with comments and trailing commas ------------------------------


def test_comments_survive_a_set():
    out = edit(TSCONFIG, "set", ".compilerOptions.target", '"es2022"')
    assert out == TSCONFIG.replace('"es2019", //', '"es2022", //')


def test_a_trailing_comma_is_kept_and_continued():
    out = edit(TSCONFIG, "set", ".compilerOptions.noEmit", "true")
    assert out == TSCONFIG.replace(
        '    "lib": ["dom", "es2019",],\n',
        '    "lib": ["dom", "es2019",],\n    "noEmit": true,\n',
    )
    out = edit(TSCONFIG, "append", ".compilerOptions.lib", '"webworker"')
    assert out == TSCONFIG.replace('"es2019",]', '"es2019", "webworker",]')


def test_append_goes_below_a_comment_on_the_last_line():
    out = edit(TSCONFIG, "append", ".include", '"scripts"')
    assert out == TSCONFIG.replace(
        '    "test" // tests\n', '    "test", // tests\n    "scripts"\n'
    )


def test_append_into_a_container_that_holds_only_a_comment():
    out = edit(TSCONFIG, "append", ".exclude", '"dist"')
    assert out == TSCONFIG.replace(
        "[\n    // nothing yet\n", '[\n    "dist"\n    // nothing yet\n'
    )


def test_del_takes_the_comment_on_its_line_and_no_other():
    out = edit(TSCONFIG, "del", ".compilerOptions.target")
    assert out == TSCONFIG.replace(
        '    "target": "es2019", // keep in sync with .browserslistrc\n', ""
    )
    out = edit(TSCONFIG, "del", ".include[1]")
    assert out == TSCONFIG.replace(
        '    "src", // sources\n    "test" // tests\n', '    "src" // sources\n'
    )


def test_a_block_comment_that_runs_on_is_not_split():
    doc = '{\n  "a": 1 /* one\n  and more */\n}\n'
    out = edit(doc, "set", ".b", "2")
    assert out == '{\n  "a": 1,\n  "b": 2 /* one\n  and more */\n}\n'


def test_strict_json_never_gains_a_comment_or_trailing_comma():
    for action, path, value in [
        ("set", ".x", "1"),
        ("append", ".keywords", '"z"'),
        ("del", ".nested", None),
        ("set", ".scripts", "{}"),
    ]:
        json.loads(edit(PACKAGE, action, path, value))


def test_comment_markers_inside_strings_are_text():
    doc = '{\n  "url": "http://example.com//a",\n  "glob": "src/**/*.ts",\n  "c": "/* x */"\n}\n'
    assert edit(doc, "set", ".d", "1") == doc.replace('"/* x */"\n', '"/* x */",\n  "d": 1\n')
    assert edit(doc, "del", ".url") == doc.replace('  "url": "http://example.com//a",\n', "")
    assert edit(doc, "set", ".glob", '"lib/**/*.ts"') == doc.replace("src/", "lib/")
    assert edit(doc, "del", ".c") == doc.replace(',\n  "c": "/* x */"', "")


def test_brackets_and_quotes_inside_strings_are_text():
    doc = '{"a": "]}", "b": ["[", "\\"", "{"], "c}": 1}'
    assert edit(doc, "append", ".b", '"]"') == doc.replace('"{"]', '"{", "]"]')
    assert edit(doc, "del", ".b[1]") == doc.replace(' "\\"",', "")
    assert edit(doc, "set", '.["c}"]', "2") == doc.replace('"c}": 1', '"c}": 2')


def test_keys_are_compared_as_strings_not_as_spelled():
    assert edit('{"\\u0061": 1}', "set", ".a", "2") == '{"\\u0061": 2}'
    assert edit('{"a": 1}', "set", '.["\\u0061"]', "2") == '{"a": 2}'
    assert edit('{"": 1, "a.b": 2}', "set", '.[""]', "3") == '{"": 3, "a.b": 2}'
    assert edit('{"": 1, "a.b": 2}', "del", '.["a.b"]') == '{"": 1}'


def test_del_removes_only_the_last_of_two_equal_keys():
    assert edit('{"a": 1, "b": 2, "a": 3}', "del", ".a") == '{"a": 1, "b": 2}'


def test_scalar_documents_and_surrounding_whitespace():
    assert edit("  \n42\n\n", "set", ".", "43") == "  \n43\n\n"
    assert edit('// header\n"x" // trailer', "set", ".", "null") == "// header\nnull // trailer"
    assert "is a number, not an object" in error("42", "set", ".a", "1")


# --- not JSON ------------------------------------------------------------


@pytest.mark.parametrize(
    "doc",
    ["", "   ", "{", '{"a": 1,, "b": 2}', "{'a': 1}", '{"a": 1} x', "[1 2]", '{"a" 1}', "/* x"],
)
def test_broken_json_is_refused_with_a_position(doc):
    message = error(doc, "set", ".a", "1")
    assert message.startswith("not valid JSON:") and "line 1" in message


def test_error_position_counts_lines():
    assert "line 3, column 3" in error('{\n  "a": 1,\n  oops\n}', "set", ".a", "2")


def test_deeply_nested_json_is_refused_not_crashed_on():
    assert "nested too deeply" in error("[" * 100000 + "]" * 100000, "set", ".a", "1")


def test_nan_and_infinity_are_read():
    doc = '{"a": NaN, "b": -Infinity}'
    assert edit(doc, "set", ".c", "1") == '{"a": NaN, "b": -Infinity, "c": 1}'


# --- every edit, checked against a model ----------------------------------


def _random_value(rng, depth=0):
    roll = rng.random()
    if depth > 2 or roll < 0.45:
        return rng.choice(
            [
                1, 0, -3, 2.5, "x", "a b", "é", "😀", "", True, False, None, 'q"uote', 10**20,
                # Strings that look like the syntax around them.
                "http://x/y", "/* not a comment */", "a // b", "]", "}", ",", "back\\slash",
            ]
        )
    if roll < 0.75:
        keys = ["a", "b", "c", "d-e", "f g", "$h", "0", "", "k]", 'k"q', "é", "a.b", "//"]
        return {rng.choice(keys): _random_value(rng, depth + 1) for _ in range(rng.randint(0, 4))}
    return [_random_value(rng, depth + 1) for _ in range(rng.randint(0, 4))]


def _random_layout(rng, value):
    style = rng.choice(["compact", "spaced", "two", "four-crlf", "tab", "mixed"])
    if style == "compact":
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if style == "spaced":
        return json.dumps(value, ensure_ascii=False)
    if style == "two":
        return json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    if style == "four-crlf":
        return json.dumps(value, indent=4, ensure_ascii=False).replace("\n", "\r\n")
    if style == "tab":
        return json.dumps(value, indent="\t", ensure_ascii=False) + "\n"
    # One entry per line at the top, everything below it inline.
    if isinstance(value, dict) and value:
        rows = (
            "  " + json.dumps(k, ensure_ascii=False) + ": " + json.dumps(v, ensure_ascii=False)
            for k, v in value.items()
        )
        return "{\n" + ",\n".join(rows) + "\n}\n"
    if isinstance(value, list) and value:
        return "[\n" + ",\n".join("  " + json.dumps(v, ensure_ascii=False) for v in value) + "\n]\n"
    return json.dumps(value)


def _all_paths(value, prefix=()):
    yield prefix
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _all_paths(child, prefix + (key,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _all_paths(child, prefix + (index,))


def _write_path(segments):
    out = "".join(
        f"[{s}]" if isinstance(s, int) else "[" + json.dumps(s, ensure_ascii=False) + "]"
        for s in segments
    )
    return "." + out


def _at(value, segments):
    for seg in segments:
        value = value[seg]
    return value


def _same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _random_step(rng, model, doc, read):
    """
    One random edit to `doc`, checked against the same change to `model`.

    Returns (model, doc) as they stand afterwards, or None when the roll
    picked something that cannot be done to this document. `read` turns the
    edited text into a value by a route that shares no code with jsonedit.
    """
    path = rng.choice(list(_all_paths(model)))
    action = rng.choice(["set", "new", "del", "append"])
    value = _random_value(rng, 1)
    written = json.dumps(value, ensure_ascii=False)
    expected = copy.deepcopy(model)
    rerunnable = True

    if action == "set":
        if path:
            _at(expected, path[:-1])[path[-1]] = value
        else:
            expected = value
        directive = ("set", _write_path(path), written)
    elif action == "new":
        target = _at(expected, path)
        if not isinstance(target, dict) or "new" in target:
            return None
        target["new"] = {"key 2": value}
        directive = ("set", _write_path(path + ("new", "key 2")), written)
    elif action == "del":
        if not path:
            return None
        del _at(expected, path[:-1])[path[-1]]
        directive = ("del", _write_path(path), None)
        # By index, a second run removes whatever moved into the gap.
        rerunnable = not isinstance(path[-1], int)
    else:
        target = _at(expected, path)
        if not isinstance(target, list):
            return None
        if not any(_same(item, value) for item in target):
            target.append(value)
        directive = ("append", _write_path(path), written)

    out = edit(doc, *directive)
    out = doc if out is None else out
    assert _same(read(out), expected), (doc, directive, out)
    if rerunnable:
        assert edit(out, *directive) is None, (out, directive)
    return expected, out


def _run_sequences(rng, lay_out, read, total):
    steps = 0
    while steps < total:
        model = _random_value(rng)
        if not isinstance(model, (dict, list)):
            continue
        doc = lay_out(rng, model)
        for _ in range(6):
            if not isinstance(model, (dict, list)):
                break
            result = _random_step(rng, model, doc, read)
            if result is not None:
                model, doc = result
                steps += 1


def test_random_edit_sequences_match_a_model():
    """
    Runs of edits to documents in every layout, each compared with the same
    change made to the parsed value, and each then run a second time to see
    that it does nothing. Layout is checked by the tests above; this one is
    about never producing the wrong document, including from the state an
    earlier edit left behind.
    """
    _run_sequences(random.Random(20261128), _random_layout, json.loads, 3000)


_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)


def _without_comments(text):
    """
    JSON-with-comments to JSON, by a route that shares nothing with jsonedit:
    drop the comments, then the commas left dangling before a bracket.
    """
    kept, pos = [""], 0
    for match in _STRING_OR_COMMENT.finditer(text):
        kept[-1] += text[pos:match.start()]
        if match.group().startswith('"'):
            kept.extend([match.group(), ""])
        pos = match.end()
    kept[-1] += text[pos:]
    # Even entries are the text between strings, odd entries the strings.
    kept[::2] = [re.sub(r",(\s*[}\]])", r"\1", part) for part in kept[::2]]
    return "".join(kept)


def _commented_layout(rng, value):
    """An indented document with comments and trailing commas scattered in."""
    lines = json.dumps(value, indent=rng.choice([2, 4]), ensure_ascii=False).split("\n")
    out = []
    for index, line in enumerate(lines):
        following = lines[index + 1].strip() if index + 1 < len(lines) else ""
        closes_next = following[:1] in ("}", "]")
        if line.strip() and not line.endswith((",", "{", "[")) and closes_next and rng.random() < 0.4:
            line += ","
        roll = rng.random()
        if roll < 0.2:
            # Comment text chosen to look like structure.
            line += " // note" + rng.choice(["", " }", ' "', " ,", " /*", " ]"])
        elif roll < 0.3:
            line += " /* note */"
        elif roll < 0.35 and following:
            line += "\n  // on its own line"
        elif roll < 0.4 and following:
            line += "\n  /* over\n   two lines */"
        out.append(line)
    return "\n".join(out) + "\n"


def test_random_edit_sequences_through_comments_and_trailing_commas():
    """The same, on documents only the comment-reading half of jsonedit accepts."""
    _run_sequences(
        random.Random(1128),
        _commented_layout,
        lambda text: json.loads(_without_comments(text)),
        3000,
    )


def test_additions_never_lose_a_comment():
    """SET of a new key and APPEND add text. They have no business removing any."""
    rng = random.Random(7)
    checked = 0
    while checked < 500:
        model = _random_value(rng)
        if not isinstance(model, dict):
            continue
        doc = _commented_layout(rng, model)
        comments = sorted(m.group() for m in _STRING_OR_COMMENT.finditer(doc) if m.group()[0] == "/")
        for path in _all_paths(model):
            target = _at(model, path)
            if isinstance(target, dict) and "added" not in target:
                out = edit(doc, "set", _write_path(path + ("added",)), '{"k": [1]}')
            elif isinstance(target, list):
                out = edit(doc, "append", _write_path(path), '"an added value"')
            else:
                continue
            after = sorted(m.group() for m in _STRING_OR_COMMENT.finditer(out) if m.group()[0] == "/")
            assert after == comments, (doc, path, out)
            checked += 1


def test_verify_refuses_a_result_that_does_not_parse(monkeypatch):
    """The net under everything else: a bad splice is caught, not written."""
    monkeypatch.setattr(jsonedit, "_splice", lambda text, edits: text[:-2])
    assert "internal error, nothing was changed" in error(PACKAGE, "set", ".version", '"2"')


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
