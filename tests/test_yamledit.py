# ./tests/test_yamledit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""yamledit: set, delete and append in YAML text, touching nothing else."""
import copy
import random
import sys

import pytest

pytest.importorskip("ruamel.yaml", reason='needs pip install "xtrshow[yaml]"')

from ruamel.yaml import YAML  # noqa: E402

from xtrshow import yamledit  # noqa: E402
from xtrshow.jsonedit import show_path  # noqa: E402
from xtrshow.structedit import EditError  # noqa: E402
from xtrshow.yamledit import edit  # noqa: E402


def load_all(text):
    """The documents in `text`, as ruamel's own loader reads them."""
    return list(YAML(typ="safe", pure=True).load_all(text))


# --- the result is the file a person would have typed ----------------------

# name -> (before, action, path, value, after)
EDITS = {
    # -- one value for another
    "a plain value, and the comment after it stays": (
        "name: demo   # the name\nv: 1\n",
        "set", ".name", "other",
        "name: other   # the name\nv: 1\n",
    ),
    "the value is written the way the patch wrote it": (
        "version: 1.2.3\n",
        "set", ".version", '"2.0"',
        'version: "2.0"\n',
    ),
    "a value that was not written": (
        "a:\nb: 1\n",
        "set", ".a", "x",
        "a: x\nb: 1\n",
    ),
    "a value that was not written, before a comment": (
        "a:   # soon\nb: 1\n",
        "set", ".a", "x",
        "a: x # soon\nb: 1\n",
    ),
    "a block scalar becomes one line": (
        "k: |\n  one\n  two\nj: 1\n",
        "set", ".k", "short",
        "k: short\nj: 1\n",
    ),
    "a plain scalar that runs over two lines": (
        "k: one\n  two\nj: 1\n",
        "set", ".k", "x",
        "k: x\nj: 1\n",
    ),
    "a value on the line below its key": (
        "k:\n  value\nj: 1\n",
        "set", ".k", "x",
        "k: x\nj: 1\n",
    ),
    "an item of a sequence": (
        "- a\n- b\n",
        "set", "[1]", "c",
        "- a\n- c\n",
    ),
    "an item that was not written": (
        "- a\n-\n- c\n",
        "set", "[1]", "b",
        "- a\n- b\n- c\n",
    ),
    "counted from the end": (
        "- a\n- b\n",
        "set", "[-1]", "c",
        "- a\n- c\n",
    ),
    "a key in quotes is found by what it says": (
        '"odd key": 1\n\'on\': push\n',
        "set", '.["odd key"]', "2",
        '"odd key": 2\n\'on\': push\n',
    ),
    "a key that looks like a keyword": (
        "on: push\ntrue: 1\n",
        "set", ".on", "pull_request",
        "on: pull_request\ntrue: 1\n",
    ),
    # -- new keys
    "a new key goes below the last one, above the comments": (
        'env:\n  A: "1"   # first\n  # B: "2"\nother: x\n',
        "set", ".env.C", "three",
        'env:\n  A: "1"   # first\n  C: three\n  # B: "2"\nother: x\n',
    ),
    "a path that does not exist yet is made": (
        "a: 1\n",
        "set", ".b.c.d", "1",
        "a: 1\nb:\n  c:\n    d: 1\n",
    ),
    "new mappings are indented the way the file indents": (
        "a:\n    b: 1\n",
        "set", ".a.c.d", "1",
        "a:\n    b: 1\n    c:\n        d: 1\n",
    ),
    "a key with a space in it is quoted": (
        "a: 1\n",
        "set", '.["odd key"]', "1",
        'a: 1\n"odd key": 1\n',
    ),
    "a key that would read as a number is quoted": (
        "a: 1\n",
        "set", '.["123"]', "x",
        'a: 1\n"123": x\n',
    ),
    "a key that would read as a boolean is quoted": (
        "a: 1\n",
        "set", ".yes", "1",
        'a: 1\n"yes": 1\n',
    ),
    "keys are quoted when the one above is": (
        "'a': 1\n",
        "set", ".b", "2",
        "'a': 1\n'b': 2\n",
    ),
    "entries set apart by blank lines stay that way": (
        "a: 1\n\nb: 2\n",
        "set", ".c", "3",
        "a: 1\n\nb: 2\n\nc: 3\n",
    ),
    "a file with no line break at the end does not gain one": (
        "a: 1",
        "set", ".b", "2",
        "a: 1\nb: 2",
    ),
    "the comments under an entry stay with it": (
        "info:\n  tags: []\n    # about tags\n\ndeps: []\n",
        "set", ".info.more", "1",
        "info:\n  tags: []\n    # about tags\n  more: 1\n\ndeps: []\n",
    ),
    "a key under a value that was not written": (
        "empty:\nz: 1\n",
        "set", ".empty.x", "1",
        "empty:\n  x: 1\nz: 1\n",
    ),
    "a key in an empty mapping opens it up": (
        "e: {}\nz: 1\n",
        "set", ".e.x", "1",
        "e:\n  x: 1\nz: 1\n",
    ),
    "a key in a mapping that starts on a dash": (
        "- a: 1\n- b: 2\n",
        "set", "[0].c", "3",
        "- a: 1\n  c: 3\n- b: 2\n",
    ),
    # -- mappings and sequences as values
    "a mapping is laid out down the page": (
        "jobs:\n  build:\n    steps:\n      - run: a\n",
        "append", ".jobs.build.steps", "{name: Test, run: pytest, with: {node: 18}}",
        "jobs:\n  build:\n    steps:\n      - run: a\n"
        "      - name: Test\n        run: pytest\n        with:\n          node: 18\n",
    ),
    "dashes level with the key, where the file writes them so": (
        "steps:\n- run: a\nother: 1\n",
        "append", ".steps", "{run: b}",
        "steps:\n- run: a\n- run: b\nother: 1\n",
    ),
    "a new list in a file with dashes level with the key": (
        "steps:\n- a\n",
        "set", ".more", "[x, y]",
        "steps:\n- a\nmore:\n- x\n- y\n",
    ),
    "wide dashes, where the file writes them so": (
        "repos:\n-   repo: local\n    hooks:\n    -   id: one\n",
        "append", ".repos[0].hooks", "{id: two, args: [--fix]}",
        "repos:\n-   repo: local\n    hooks:\n    -   id: one\n"
        "    -   id: two\n        args:\n        -   --fix\n",
    ),
    "a list on one line gains an item on that line": (
        "branches: [main]\n",
        "append", ".branches", "dev",
        "branches: [main, dev]\n",
    ),
    "a new list goes on one line where the file's lists do": (
        "branches: [main]\n",
        "set", ".tags", "[a, b]",
        "branches: [main]\ntags: [a, b]\n",
    ),
    "a new list goes down the page where the file's lists do": (
        "a:\n  - x\n",
        "set", ".b", "[1, 2]",
        "a:\n  - x\nb:\n  - 1\n  - 2\n",
    ),
    "a list down the page is replaced down the page": (
        "a:\n  - x\n  - y\nz: 1\n",
        "set", ".a", "[p]",
        "a:\n  - p\nz: 1\n",
    ),
    "a list on one line is replaced on one line": (
        "a: [x, y]\n",
        "set", ".a", "[p, q, r]",
        "a: [p, q, r]\n",
    ),
    "what is under a key is written as it is elsewhere in the file": (
        "pkgs:\n  a:\n    resolution: {integrity: sha-a}\n"
        "  b:\n    resolution: {integrity: sha-b}\n",
        "set", ".pkgs.c", "{resolution: {integrity: sha-c}, deps: {a: 1}}",
        "pkgs:\n  a:\n    resolution: {integrity: sha-a}\n"
        "  b:\n    resolution: {integrity: sha-b}\n"
        "  c:\n    resolution: {integrity: sha-c}\n    deps:\n      a: 1\n",
    ),
    "a mapping where a plain value was, and the comment stays on the key": (
        "name: demo   # the name\nv: 1\n",
        "set", ".name", "{a: 1, b: 2}",
        "name: # the name\n  a: 1\n  b: 2\nv: 1\n",
    ),
    "a plain value where a mapping was": (
        "a:\n  b: 1\n  c: 2\nz: 1\n",
        "set", ".a", "none",
        "a: none\nz: 1\n",
    ),
    "a mapping where a sequence item was": (
        "- a\n- b\n",
        "set", "[0]", "{k: v, j: w}",
        "- k: v\n  j: w\n- b\n",
    ),
    "a sequence inside a sequence": (
        "- - a\n  - b\n- c\n",
        "append", "[0]", "z",
        "- - a\n  - b\n  - z\n- c\n",
    ),
    "an empty mapping": (
        "a: 1\n",
        "set", ".b", "{}",
        "a: 1\nb: {}\n",
    ),
    "appending where there is no list yet makes one": (
        "a: 1\n",
        "append", ".tags", "x",
        "a: 1\ntags:\n  - x\n",
    ),
    "appending to a value that was not written": (
        "tags:\nz: 1\n",
        "append", ".tags", "x",
        "tags:\n  - x\nz: 1\n",
    ),
    "appending to an empty list opens it up": (
        "tags: []\nz: 1\n",
        "append", ".tags", "x",
        "tags:\n  - x\nz: 1\n",
    ),
    "a value given as a one-line block mapping": (
        "a: 1\n",
        "set", ".b", "k: v",
        "a: 1\nb:\n  k: v\n",
    ),
    # -- inside brackets and braces
    "a new key in braces": (
        "a: {x: 1, y: 2}\n",
        "set", ".a.z", "3",
        "a: {x: 1, y: 2, z: 3}\n",
    ),
    "a list written one item per line": (
        "a: [\n  x,\n  y\n]\n",
        "append", ".a", "z",
        "a: [\n  x,\n  y,\n  z\n]\n",
    ),
    "a trailing comma is kept": (
        "a: [\n  x,\n  y,\n]\n",
        "append", ".a", "z",
        "a: [\n  x,\n  y,\n  z,\n]\n",
    ),
    "a plain value with a comma gets quotes inside brackets": (
        "a: [x]\n",
        "append", ".a", "y, z",
        'a: [x, "y, z"]\n',
    ),
    "a file that is JSON": (
        '{"a": 1, "b": [1, 2]}\n',
        "set", ".c", "true",
        '{"a": 1, "b": [1, 2], "c": true}\n',
    ),
    "a key in braces that has no value": (
        "a: {p, q}\n",
        "set", ".a.p", "1",
        "a: {p: 1, q}\n",
    ),
    "a value in braces that was not written": (
        "a: {k: , j: 2}\n",
        "set", ".a.k", "1",
        "a: {k: 1, j: 2}\n",
    ),
    "a key in an empty mapping inside brackets": (
        "a: [{}, x]\n",
        "set", ".a[0].k", "v",
        "a: [{k: v}, x]\n",
    ),
    # -- deleting
    "a key goes with its line and the comment on it": (
        "a: 1\nb: 2  # two\nc: 3\n",
        "del", ".b", None,
        "a: 1\nc: 3\n",
    ),
    "a key goes with everything under it": (
        "a:\n  x: 1\n  y:\n    - 1\n    - 2\nb: 2\n",
        "del", ".a.y", None,
        "a:\n  x: 1\nb: 2\n",
    ),
    "a mapping's only key leaves it empty": (
        "a:\n  x: 1\nb: 2\n",
        "del", ".a.x", None,
        "a: {}\nb: 2\n",
    ),
    "a sequence's only item leaves it empty": (
        "a:\n  - x\nb: 2\n",
        "del", ".a[0]", None,
        "a: []\nb: 2\n",
    ),
    "the key on the line of the dash": (
        "- a: 1\n  b: 2\n- c: 3\n",
        "del", "[0].a", None,
        "- b: 2\n- c: 3\n",
    ),
    "a blank line goes with an entry from the middle": (
        "a: 1\n\nb: 2\n\nc: 3\n",
        "del", ".b", None,
        "a: 1\n\nc: 3\n",
    ),
    "a blank line goes with the last entry": (
        "a: 1\n\nb: 2\n\nc: 3\n",
        "del", ".c", None,
        "a: 1\n\nb: 2\n",
    ),
    "a blank line goes with the first entry": (
        "a: 1\n\nb: 2\n\nc: 3\n",
        "del", ".a", None,
        "b: 2\n\nc: 3\n",
    ),
    "the last line of a file with no line break at the end": (
        "a: 1\nb: 2",
        "del", ".b", None,
        "a: 1",
    ),
    "the comments under an entry go with it": (
        "tags: []\n  # about tags\nnext: 1\n",
        "del", ".tags", None,
        "next: 1\n",
    ),
    "an item from the middle of a sequence": (
        "- a\n- b\n- c\n",
        "del", "[1]", None,
        "- a\n- c\n",
    ),
    "a key from braces": (
        "a: {x: 1, y: 2}\n",
        "del", ".a.x", None,
        "a: {y: 2}\n",
    ),
    "the last key from braces": (
        "a: {x: 1, y: 2}\n",
        "del", ".a.y", None,
        "a: {x: 1}\n",
    ),
    "an item from a list written one per line": (
        "a: [\n  x,\n  y\n]\n",
        "del", ".a[1]", None,
        "a: [\n  x\n]\n",
    ),
    # -- block scalars keep what is theirs
    "the blank lines of a |+ scalar are its own": (
        "k: |+\n  text\n\nj: 1\n\nz: 2\n",
        "del", ".j", None,
        "k: |+\n  text\n\nz: 2\n",
    ),
    "a new key after a block scalar": (
        "k: |\n  one\n  two\n",
        "set", ".j", "1",
        "k: |\n  one\n  two\nj: 1\n",
    ),
    "a new key after a |+ scalar gets no blank line of its own": (
        "a: 1\n\nk: |+\n  text\n\n",
        "set", ".j", "1",
        "a: 1\n\nk: |+\n  text\n\nj: 1\n",
    ),
    # -- anchors, aliases and tags
    "a value changed inside an anchored mapping": (
        "base: &base\n  restart: always\nweb: *base\n",
        "set", ".base.restart", '"no"',
        'base: &base\n  restart: "no"\nweb: *base\n',
    ),
    "an anchor stays on the place it names": (
        "port: &port 80\nother: *port\n",
        "set", ".port", "8080",
        "port: &port 8080\nother: *port\n",
    ),
    "an anchor stays when its mapping is replaced": (
        "base: &base\n  a: 1\nweb: *base\n",
        "set", ".base", "{b: 2, c: 3}",
        "base: &base\n  b: 2\n  c: 3\nweb: *base\n",
    ),
    "an alias is replaced by a value of its own": (
        "port: &port 80\nother: *port\n",
        "set", ".other", "81",
        "port: &port 80\nother: 81\n",
    ),
    "a value can be an alias": (
        "base: &base\n  a: 1\n",
        "set", ".web", "*base",
        "base: &base\n  a: 1\nweb: *base\n",
    ),
    "a key that came through a merge is overridden where it is used": (
        "base: &base\n  restart: always\nweb:\n  <<: *base\n  image: nginx\n",
        "set", ".web.restart", "never",
        "base: &base\n  restart: always\nweb:\n  <<: *base\n  image: nginx\n"
        "  restart: never\n",
    ),
    "a tag is part of the value": (
        "Role: !Ref OldRole\n",
        "set", ".Role", "!GetAtt NewRole.Arn",
        "Role: !GetAtt NewRole.Arn\n",
    ),
    "a value without a tag takes the old tag away": (
        "Role: !Ref OldRole\n",
        "set", ".Role", "literal",
        "Role: literal\n",
    ),
    # -- more than one document
    "the document is the first step of the path": (
        "kind: Service\n---\nkind: Deployment\nspec:\n  replicas: 1\n",
        "set", "[1].spec.replicas", "3",
        "kind: Service\n---\nkind: Deployment\nspec:\n  replicas: 3\n",
    ),
    "a new key in the first of two documents": (
        "kind: Service\n---\nkind: Deployment\n",
        "set", "[0].metadata.name", "web",
        "kind: Service\nmetadata:\n  name: web\n---\nkind: Deployment\n",
    ),
    "a document that only has its marker": (
        "---\n",
        "set", ".a.b", "1",
        "---\na:\n  b: 1\n",
    ),
    # -- files with nothing in them
    "an empty file": (
        "",
        "set", ".a.b", "1",
        "a:\n  b: 1\n",
    ),
    "a file of comments": (
        "# nothing yet",
        "append", ".items", "x",
        "# nothing yet\nitems:\n  - x\n",
    ),
}


@pytest.mark.parametrize("case", sorted(EDITS))
def test_the_result_is_what_a_person_would_have_typed(case):
    before, action, path, value, after = EDITS[case]
    assert edit(before, action, path, value) == after


@pytest.mark.parametrize("case", sorted(EDITS))
def test_the_same_directive_again_changes_nothing(case):
    before, action, path, value, after = EDITS[case]
    if action == "del" and "[" in path and '["' not in path:
        return  # Deleting by position is not: the next item moves up.
    assert edit(after, action, path, value) is None


@pytest.mark.parametrize("case", sorted(EDITS))
def test_line_endings_and_the_byte_order_mark_are_the_files_own(case):
    before, action, path, value, after = EDITS[case]
    if "\n" not in before:
        return  # No line ending of its own to keep.
    crlf = "\ufeff" + before.replace("\n", "\r\n")
    assert edit(crlf, action, path, value) == "\ufeff" + after.replace("\n", "\r\n")


# --- nothing to do ---------------------------------------------------------


@pytest.mark.parametrize(
    "before, action, path, value",
    [
        ("a: web\n", "set", ".a", '"web"'),
        ("a: web\n", "set", ".a", "'web'"),
        ('a: "web"\n', "set", ".a", "web"),
        ("a: 1\n", "set", ".a", "1"),
        ("a: ~\n", "set", ".a", "null"),
        ("a:\n", "set", ".a", "null"),
        ("a: null\n", "set", ".a", "~"),
        ("a: [x, y]\n", "set", ".a", "[x, y]"),
        ("a:\n  - x\n  - y\n", "set", ".a", "[x, y]"),
        ("a: {k: 1, j: 2}\n", "set", ".a", "{j: 2, k: 1}"),
        ("a: &anchor 5\nb: *anchor\n", "set", ".a", "5"),
        ("a: [x]\n", "append", ".a", "x"),
        ("a: [x]\n", "append", ".a", '"x"'),
        ("a:\n  - k: v\n    j: w\n", "append", ".a", "{j: w, k: v}"),
        ("a: 1\n", "del", ".b", None),
        ("a: 1\n", "del", ".b.c[3]", None),
        ("a:\n", "del", ".a.b", None),
        ("", "del", ".a", None),
    ],
)
def test_a_file_that_already_says_so_is_left_alone(before, action, path, value):
    assert edit(before, action, path, value) is None


@pytest.mark.parametrize(
    "before, value, after",
    [
        # A number and the string of its digits are different things.
        ("a: 1\n", '"1"', 'a: "1"\n'),
        ("a: 1\n", "1.0", "a: 1.0\n"),
        # Whether a bare `yes` is a string depends on who reads the file, so
        # asking for the string is asking for the quotes.
        ("a: yes\n", '"yes"', 'a: "yes"\n'),
        ('a: "on"\n', "on", "a: on\n"),
    ],
)
def test_values_that_only_look_alike_are_not_the_same(before, value, after):
    assert edit(before, "set", ".a", value) == after


# --- what cannot be done, and what the message says ------------------------


@pytest.mark.parametrize(
    "before, action, path, value, says",
    [
        ("a: 1\n", "set", "a", "1", "YAML paths look like .name.items[0]"),
        ("a: 1\n", "set", ".a", "", "expected a value after `=`"),
        ("a: 1\n", "set", ".a", "[1", "the value has to be one line of YAML"),
        ("a: 1\n", "set", ".a", "#fff", "`#` starts a comment in YAML"),
        ("a: 1\n", "set", ".a", "x # y", "`#` starts a comment in YAML"),
        ("a: 1\n", "set", ".a", "|", "starts a multi-line scalar"),
        ("a: 1\n", "set", ".a.b", "1", ".a is 1, not a mapping"),
        ("a: 1\n", "append", ".a", "x", ".a is 1, not a sequence"),
        ("a: ~\n", "set", ".a.b", "1", ".a is ~, not a mapping"),
        ("a: {}\n", "append", ".a", "x", ".a is a mapping, not a sequence"),
        ("a: [x]\n", "set", ".a.b", "1", ".a is a sequence, not a mapping"),
        ("a: [x]\n", "set", ".a[3]", "1", ".a[3] is out of range: .a has 1 item"),
        ("a:\n", "set", ".a[0]", "1", "use ! APPEND to add one"),
        ("a: 1\n", "set", ".b[0].c", "1", "it has a sequence index"),
        ("a: 1\n", "del", ".", None, "use ! DELETE FILE"),
        ("a: [1\n", "set", ".a", "1", "not valid YAML"),
        ("a: *nowhere\n", "set", ".b", "1", "*nowhere has no anchor"),
        (
            "a: 1\n---\nb: 2\n", "set", ".a", "2",
            "this file holds 2 YAML documents",
        ),
        ("a: 1\n---\nb: 2\n", "set", "[2].a", "2", "[2] is out of range"),
        ("a: 1\n---\nb: 2\n", "del", "[0]", None, "[0] is a whole document"),
        (
            "x: &x 1\ny: *x\n", "set", ".y.z", "1",
            ".y is the alias *x: change the value where &x is defined",
        ),
        (
            "x: &x 1\ny: *x\n", "del", ".x", None,
            "this would remove the anchor &x, which *x",
        ),
        (
            "x: &x\n  k: &k 1\ny: *k\n", "set", ".x", "{j: 2}",
            "this would remove the anchor &k, which *k",
        ),
        (
            "a: 1\n", "set", ".b", "*nowhere",
            "the value uses *nowhere, and the file has no anchor &nowhere",
        ),
        (
            "base: &b\n  k: 1\nweb:\n  <<: *b\n", "del", ".web.k", None,
            ".web.k is not written here: it comes in through the merge key",
        ),
        (
            "base: &b\n  k:\n    j: 1\nweb:\n  <<: *b\n", "set", ".web.k.j", "2",
            ".web.k is not written here: it comes in through the merge key",
        ),
        (
            "? [a, b]\n: 1\nc: 2\n", "set", ".d", "3",
            "cannot add to or delete from",
        ),
        ("a: [x: 1, y]\n", "set", ".a[0].z", "3", "cannot add to or delete from"),
        (
            "k: |\n  text", "set", ".j", "1",
            "the file ends inside a block scalar",
        ),
    ],
)
def test_refusals_say_why(before, action, path, value, says):
    with pytest.raises(EditError) as caught:
        edit(before, action, path, value)
    assert says in str(caught.value)


def test_a_file_cut_short_inside_a_block_scalar_can_still_be_changed_above():
    # Only a line added below the scalar would change it.
    assert edit("a: 1\nk: |\n  text", "set", ".a", "2") == "a: 2\nk: |\n  text"
    assert edit("a: 1\nk: |-\n  text", "set", ".j", "2") == "a: 1\nk: |-\n  text\nj: 2"


def test_without_the_package_the_message_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "ruamel.yaml", None)
    with pytest.raises(EditError) as caught:
        edit("a: 1\n", "set", ".a", "2")
    assert 'pip install "xtrshow[yaml]"' in str(caught.value)


# --- the check that stands behind every edit -------------------------------


def test_a_splice_that_lands_in_the_wrong_column_is_never_returned(monkeypatch):
    """
    In YAML a line one column out is still a valid file; it just says
    something else. Break the layout on purpose and the edit must be refused,
    not handed back.
    """
    real = yamledit._insert_block

    def one_column_out(text, style, node, *rest):
        (start, end, new), = real(text, style, node, *rest)
        return [(start, end, new.replace("\n  ", "\n ", 1))]

    monkeypatch.setattr(yamledit, "_insert_block", one_column_out)
    before = "a:\n  b:\n    c: 1\n  d: 2\nz: 1\n"
    with pytest.raises(EditError) as caught:
        edit(before, "set", ".a.e", "3")
    assert "internal error, nothing was changed" in str(caught.value)


def test_a_value_changed_somewhere_else_is_never_returned(monkeypatch):
    real = yamledit._put

    def and_one_more(text, *rest):
        return real(text, *rest) + [(0, 1, "A")]

    monkeypatch.setattr(yamledit, "_put", and_one_more)
    with pytest.raises(EditError) as caught:
        edit("a: 1\nb: 2\n", "set", ".b", "3")
    assert "internal error, nothing was changed" in str(caught.value)


# --- random documents, checked against ruamel's own loader ------------------
#
# Hand-written cases cover the layouts someone thought of. This covers the
# rest: a few hundred generated files in every mix of styles (two and four
# spaces, dashes level with the key or not, brackets on one line or many,
# comments, blank lines, block scalars, CRLF, a byte-order mark, no final
# line break, several documents), each put through a run of random
# directives. After every one the file is loaded again by ruamel and compared
# with the same change made to plain Python data.

WORDS = ["alpha", "beta", "gamma", "web", "db", "main", "dev", "x86_64", "a/b", "v1.2"]
KEYS = [
    "name", "on", "env", "steps", "run", "with", "image", "ports", "tags", "k",
    "odd key", "a.b", "x-y", "123", "yes", "with:colon",
]
COMMENTS = ["# note", "# why: because", "#x", "# a: b"]
VALUES = [
    "alpha", "omega", '"quoted text"', "'single'", "42", "3.5", "true", "null",
    "[a, b]", "[]", "{}", "{k: v}", "{name: Test, run: pytest, with: {node: 18}}",
    "[1, [2, 3]]", "{list: [x, y], map: {p: q}}", "plain words here", '"a, b"',
    "- x", "k: v", "[{a: 1}, {b: 2}]", '"1"', "1",
]
NEW_KEYS = ["added", "new-key", "x.y", "odd one", "42", "true", "zeta"]


class Scribe:
    """Writes one random YAML file in one random mix of styles."""

    def __init__(self, rng):
        self.r = rng
        self.unit = rng.choice([2, 2, 2, 4])
        self.level_dashes = rng.random() < 0.3
        self.comments = rng.random() < 0.5
        self.blanks = rng.random() < 0.4
        self.brackets = rng.random() < 0.3

    def key(self, used):
        for _ in range(20):
            key = self.r.choice(KEYS)
            if key not in used:
                break
        else:
            key = f"key{len(used)}"
        used.add(key)
        if key in ("123", "yes", "with:colon") or " " in key:
            return f'"{key}"' if self.r.random() < 0.5 else f"'{key}'"
        return f'"{key}"' if self.r.random() < 0.1 else key

    def scalar(self, flow):
        r = self.r
        pick = r.random()
        if pick < 0.35:
            return r.choice(WORDS)
        if pick < 0.45:
            return f'"{r.choice(WORDS)} {r.choice(WORDS)}"'
        if pick < 0.52:
            return f"'{r.choice(WORDS)}'"
        if pick < 0.62:
            return str(r.randint(0, 99))
        if pick < 0.67:
            return r.choice(["1.5", "true", "false"])
        if pick < 0.74:
            return r.choice(["~", "null"])
        if pick < 0.80 and not flow:
            return f"{r.choice(WORDS)} {r.choice(WORDS)}"
        if pick < 0.88:
            return ""  # not written
        return r.choice(['"a, b"', '"#c"', "'[x]'", '"1"'])

    def trail(self):
        if self.comments and self.r.random() < 0.25:
            return "  " + self.r.choice(COMMENTS)
        return ""

    def between(self, pad):
        lines = []
        if self.blanks and self.r.random() < 0.35:
            lines.append("")
        if self.comments and self.r.random() < 0.15:
            lines.append(pad + self.r.choice(COMMENTS))
        return lines

    def flow(self, depth):
        r = self.r
        pick = r.random()
        if depth > 2 or pick < 0.5:
            return self.scalar(True) or "null"
        if pick < 0.75:
            return "[" + ", ".join(self.flow(depth + 1) for _ in range(r.randint(0, 3))) + "]"
        used = set()
        return "{" + ", ".join(
            f"{self.key(used)}: {self.flow(depth + 1)}" for _ in range(r.randint(0, 3))
        ) + "}"

    def long_flow(self, head, indent):
        r = self.r
        inner = " " * (indent + self.unit)
        seq = r.random() < 0.5
        count = r.randint(1, 3)
        used = set()
        trailing = r.random() < 0.3
        lines = [head + (" [" if seq else " {")]
        for i in range(count):
            item = self.flow(1)
            if not seq:
                item = f"{self.key(used)}: {item}"
            comma = "," if i < count - 1 or trailing else ""
            note = "  # c" if self.comments and r.random() < 0.2 else ""
            lines.append(inner + item + comma + note)
        return lines + [" " * indent + ("]" if seq else "}")]

    def node(self, depth, indent):
        """(one line, None) or (None, block lines indented by `indent`)."""
        r = self.r
        pick = r.random()
        if depth >= 4 or pick < 0.3:
            return self.scalar(False), None
        if pick < 0.4 or (self.brackets and pick < 0.6):
            return self.flow(0), None
        pad = " " * indent
        used = set()
        lines = []
        for i in range(r.randint(1, 4)):
            if i:
                lines += self.between(pad)
            if pick < 0.75:
                lines += self.entry(pad + self.key(used) + ":", depth, indent, True)
            else:
                lines += self.entry(pad + "-", depth, indent, False)
        return None, lines

    def entry(self, head, depth, indent, is_key):
        r = self.r
        if r.random() < 0.08:
            pad = " " * (indent + self.unit)
            lines = [pad + r.choice(WORDS) + " " + r.choice(WORDS) for _ in range(r.randint(1, 3))]
            if r.random() < 0.3:
                lines.append("")
            return [f"{head} {r.choice(['|', '>', '|-', '|+', '>-'])}"] + lines
        if r.random() < 0.06:
            return self.long_flow(head, indent)
        one, lines = self.node(depth + 1, indent + (self.unit if is_key else 2))
        if lines is None:
            return [head + (" " + one if one else "") + self.trail()]
        if not is_key:
            if r.random() < 0.85:
                return [head + " " + lines[0].lstrip()] + lines[1:]
            return [head + self.trail()] + lines
        if self.level_dashes and lines[0].lstrip().startswith("-"):
            lines = [line[self.unit:] if line.strip() else line for line in lines]
        return [head + self.trail()] + lines

    def text(self):
        r = self.r
        count = 1 if r.random() < 0.85 else r.randint(2, 3)
        out = ["# header"] if self.comments and r.random() < 0.3 else []
        for _ in range(count):
            if count > 1 or r.random() < 0.15:
                out.append("---")
            one, lines = self.node(0, 0)
            if lines is None:
                lines = self.entry(self.key(set()) + ":", 0, 0, True)
            out += lines
        text = "\n".join(out)
        if r.random() < 0.9:
            text += "\n"
        if r.random() < 0.15:
            text = text.replace("\n", "\r\n")
        if r.random() < 0.08:
            text = "\ufeff" + text
        return text, count


def same(a, b):
    """Equal, and of the same type all the way down: 1 is not 1.0 or True."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


class Refused(Exception):
    """The directive cannot be applied to this data."""


def by_hand(data, segments, action, value):
    """What the directive means for loaded data, worked out without yamledit."""
    holder = [copy.deepcopy(data)]
    parent, key = holder, 0
    for n, seg in enumerate(segments):
        node = parent[key]
        if isinstance(seg, str):
            if node is None and action != "del":
                parent[key] = node = {}
            if node is None:
                return holder[0]
            if not isinstance(node, dict):
                raise Refused()
            if seg not in node:
                if action == "del":
                    return holder[0]
                if any(isinstance(s, int) for s in segments[n + 1:]):
                    raise Refused()
                for step in segments[n:-1]:
                    node[step] = {}
                    node = node[step]
                node[segments[-1]] = [value] if action == "append" else value
                return holder[0]
            parent, key = node, seg
        else:
            if node is None and action == "del":
                return holder[0]
            if not isinstance(node, list):
                raise Refused()
            index = seg + len(node) if seg < 0 else seg
            if not 0 <= index < len(node):
                if action == "del":
                    return holder[0]
                raise Refused()
            parent, key = node, index
    if action == "del":
        if not segments:
            raise Refused()
        del parent[key]
    elif action == "set":
        parent[key] = value
    elif parent[key] is None:
        parent[key] = [value]
    elif isinstance(parent[key], list):
        if not any(same(item, value) for item in parent[key]):
            parent[key].append(value)
    else:
        raise Refused()
    return holder[0]


def random_path(rng, data):
    """A path into `data`: mostly one that exists, sometimes a step beyond."""
    segments = []
    node = data
    while rng.random() < 0.75:
        if isinstance(node, dict) and node:
            key = rng.choice(list(node))
            if not isinstance(key, str):
                break
            segments.append(key)
            node = node[key]
        elif isinstance(node, list) and node:
            index = rng.randrange(len(node))
            segments.append(index if rng.random() < 0.7 else index - len(node))
            node = node[index]
        else:
            break
    pick = rng.random()
    if pick < 0.35:
        segments.append(rng.choice(NEW_KEYS))
        if rng.random() < 0.3:
            segments.append(rng.choice(NEW_KEYS))
    elif pick < 0.42:
        segments.append(rng.randint(0, 6))
    return segments


@pytest.mark.parametrize("seed", range(250))
def test_random_edits_agree_with_the_yaml_library(seed):
    rng = random.Random(seed)
    text, count = Scribe(rng).text()
    docs = load_all(text)
    assert len(docs) == count
    for _ in range(6):
        which = rng.randrange(len(docs))
        segments = random_path(rng, docs[which])
        action = rng.choice(["set", "set", "append", "del"])
        source = None if action == "del" else rng.choice(VALUES)
        value = None if action == "del" else load_all(source)[0]
        path = show_path(([which] if len(docs) > 1 else []) + segments)
        told = f"! {action.upper()} {path} = {source}\n{text}"

        try:
            want = by_hand(docs[which], segments, action, value)
            refused = False
        except Refused:
            want, refused = None, True
        try:
            out = edit(text, action, path, source)
        except EditError as e:
            message = str(e)
            assert "internal error" not in message, told
            assert "layout near" not in message, told
            if not refused:
                # Two refusals plain data cannot foresee: a `null` that is
                # spelled out is not a place to put keys, and a file cut
                # short inside a block scalar cannot take a line below it.
                assert (
                    "ends inside a block scalar" in message
                    or " is ~, not a " in message
                    or " is null, not a " in message
                ), f"{message}\n{told}"
            continue
        assert not refused, told

        if out is None:
            if action != "append":
                assert same(want, docs[which]), told
            continue
        got = load_all(out)
        expect = list(docs)
        expect[which] = want
        if action == "append" and not same(got[which], want):
            # An item that loads equal to one already there but is written
            # differently (`1` next to `"1"` is not this; `yes` next to
            # `"yes"` is) is appended, as jsonedit appends 1.0 next to 1.
            also = copy.deepcopy(docs[which])
            node = also
            for seg in segments:
                node = node[seg]
            node.append(value)
            expect[which] = also
        assert len(got) == len(expect), told
        assert all(same(g, e) for g, e in zip(got, expect)), f"{told}\n->\n{out}"

        positional = action == "del" and any(isinstance(s, int) for s in segments)
        if not positional:
            assert edit(out, action, path, source) is None, f"{told}\n->\n{out}"
        assert out.startswith("\ufeff") == text.startswith("\ufeff"), told
        if "\r\n" in out:
            assert "\n" not in out.replace("\r\n", ""), told
        elif "\n" in out:
            assert "\r\n" not in text, told
        text, docs = out, got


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
