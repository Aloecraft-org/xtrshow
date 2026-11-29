# ./tests/test_struct_directives.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""`! SET`, `! DEL` and `! APPEND`: structured edits to JSON, XML and YAML files."""
import os
import stat
import sys
from pathlib import Path

import pytest

from xtrshow import repatch, structedit
from xtrshow.repatch import apply_changes, parse_multi_file_patch, revert_file
from xtrshow.structedit import EditError, detect_format

PACKAGE = """{
  "name": "demo",
  "version": "1.0.0",
  "keywords": ["a", "b"],
  "scripts": {
    "build": "tsc"
  }
}
"""

POM = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <version>1.0.0</version>
  <dependencies>
    <dependency>
      <artifactId>junit</artifactId>
      <version>4.12</version>
    </dependency>
  </dependencies>
</project>
"""


@pytest.fixture
def proj(tmp_path, monkeypatch):
    d = tmp_path / "proj"
    d.mkdir()
    monkeypatch.chdir(d)
    (d / "package.json").write_text(PACKAGE)
    (d / "pom.xml").write_text(POM)
    return d


def apply(patch):
    return apply_changes(parse_multi_file_patch(patch))


def statuses(results):
    return [i["status"] for r in results for i in r["items"]]


def ops(patch, name="f.json"):
    return parse_multi_file_patch(f"--- a/{name}\n{patch}\n")[name]


# --- parsing -------------------------------------------------------------


def test_parser_records_the_directives():
    changes = parse_multi_file_patch(
        "--- a/package.json\n"
        "@ Bump the version\n"
        '! SET .version = "1.1.0"\n'
        "! DEL .scripts.old\n"
        '! APPEND .keywords = "cli"\n'
    )
    assert changes["package.json"] == [
        {
            "patch_line": 3,
            "op": "set",
            "path": ".version",
            "value": '"1.1.0"',
            "raw": '! SET .version = "1.1.0"',
            "annotation": "Bump the version",
        },
        {
            "patch_line": 4,
            "op": "del",
            "path": ".scripts.old",
            "value": None,
            "raw": "! DEL .scripts.old",
            "annotation": None,
        },
        {
            "patch_line": 5,
            "op": "append",
            "path": ".keywords",
            "value": '"cli"',
            "raw": '! APPEND .keywords = "cli"',
            "annotation": None,
        },
    ]


@pytest.mark.parametrize(
    "line",
    ["! SET .a = 1", "!SET .a = 1", "! set .a = 1", "!  Set   .a   =   1  ", "  ! SET .a=1"],
)
def test_parser_is_relaxed_about_case_and_spacing(line):
    op = ops(line)[0]
    assert (op["op"], op["path"], op["value"]) == ("set", ".a", "1")


@pytest.mark.parametrize(
    "line, path, value",
    [
        ('! SET .env["A=B"] = "x=y"', '.env["A=B"]', '"x=y"'),
        ("! SET .a['='] = 1", ".a['=']", "1"),
        ("! SET //item[@id='x=1']/name = a = b", "//item[@id='x=1']/name", "a = b"),
        ("! SET //item[name='x']/@href = http://h/?a=1", "//item[name='x']/@href", "http://h/?a=1"),
        ("! SET /a/b =", "/a/b", ""),
        ("! APPEND /a = <b c='1'/>", "/a", "<b c='1'/>"),
    ],
)
def test_the_first_bare_equals_sign_ends_the_path(line, path, value):
    op = ops(line)[0]
    assert (op["path"], op["value"]) == (path, value)


@pytest.mark.parametrize(
    "line, usage",
    [
        ("! SET", "! SET path = value"),
        ("! SET .a", "! SET path = value"),
        ("! SET = 1", "! SET path = value"),
        ("! APPEND .a", "! APPEND path = value"),
        ("! DEL", "! DEL path"),
        ("! DEL .a = 1", "! DEL path"),
    ],
)
def test_malformed_directive_is_kept_so_it_can_fail_loudly(proj, line, usage, capsys):
    op = ops(line, "package.json")[0]
    assert op["path"] is None

    results = apply(f"--- a/package.json\n{line}\n")
    assert statuses(results) == ["FAILED"]
    assert f"expected `{usage}`" in capsys.readouterr().out
    assert (proj / "package.json").read_text() == PACKAGE


def test_delete_file_is_still_delete_file():
    """`! DEL` must not shadow the older directive that starts the same way."""
    for line in ("! DELETE FILE", "! DELETE", "!DELETE FILE"):
        block = ops(line)[0]
        assert "op" not in block and block["annotation"] == "Delete file"


def test_similar_words_are_not_directives():
    for line in ("! SETUP .a = 1", "! APPENDIX .a = 1", "! DELTA .a", "! DELETED .a"):
        assert parse_multi_file_patch(f"--- a/f.json\n{line}\n") == {}


def test_directive_before_any_file_header_is_ignored():
    assert parse_multi_file_patch("! SET .a = 1\n") == {}


def test_directive_text_inside_a_block_is_content(proj):
    (proj / "doc.md").write_text("intro\n")
    results = apply("--- a/doc.md\n<<<<\nintro\n====\nintro\n! SET .a = 1\n>>>>\n")
    assert statuses(results) == ["APPLIED"]
    assert (proj / "doc.md").read_text() == "intro\n! SET .a = 1\n"


# --- applying ------------------------------------------------------------


def test_json_directives_apply_in_order(proj, capsys):
    results = apply(
        "--- a/package.json\n"
        '! SET .version = "1.1.0"\n'
        '! SET .scripts.lint = "eslint ."\n'
        '! APPEND .keywords = "cli"\n'
        "! DEL .name\n"
    )
    assert statuses(results) == ["APPLIED"] * 4
    assert (proj / "package.json").read_text() == """{
  "version": "1.1.0",
  "keywords": ["a", "b", "cli"],
  "scripts": {
    "build": "tsc",
    "lint": "eslint ."
  }
}
"""
    out = capsys.readouterr().out
    assert '🧩 package.json ... SET .version = "1.1.0"' in out
    assert "🧩 package.json ... DEL .name" in out


def test_xml_directives_apply_in_order(proj):
    results = apply(
        "--- a/pom.xml\n"
        "! SET //dependency[artifactId='junit']/version = 4.13.2\n"
        "! SET /project/version = 1.1.0\n"
        "! APPEND /project/dependencies = <dependency><artifactId>mockito</artifactId></dependency>\n"
        "! SET /project/@child.inherit = false\n"
    )
    assert statuses(results) == ["APPLIED"] * 4
    assert (proj / "pom.xml").read_text() == """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0" child.inherit="false">
  <version>1.1.0</version>
  <dependencies>
    <dependency>
      <artifactId>junit</artifactId>
      <version>4.13.2</version>
    </dependency>
    <dependency>
      <artifactId>mockito</artifactId>
    </dependency>
  </dependencies>
</project>
"""


def test_a_later_directive_sees_what_an_earlier_one_did(proj):
    apply('--- a/package.json\n! SET .a = {}\n! SET .a.b = [1]\n! APPEND .a.b = 2\n')
    assert '"a": {\n    "b": [\n      1,\n      2\n    ]\n  }' in (proj / "package.json").read_text()


def test_rerun_reports_already_applied(proj, capsys):
    patch = (
        "--- a/package.json\n"
        '! SET .version = "1.1.0"\n'
        '! APPEND .keywords = "cli"\n'
        "! DEL .name\n"
    )
    apply(patch)
    after = (proj / "package.json").read_text()
    capsys.readouterr()

    results = apply(patch)
    assert statuses(results) == ["SKIPPED"] * 3
    assert (proj / "package.json").read_text() == after
    out = capsys.readouterr().out
    assert out.count("[Already Applied]") == 2 and out.count("[Already Absent]") == 1


def test_one_failure_does_not_stop_the_rest(proj, capsys):
    results = apply(
        "--- a/package.json\n"
        '! SET .version = "1.1.0"\n'
        "! SET .keywords[9] = 1\n"
        "! SET .name = unquoted\n"
        "! DEL .scripts\n"
    )
    assert statuses(results) == ["APPLIED", "FAILED", "FAILED", "APPLIED"]
    text = (proj / "package.json").read_text()
    assert '"version": "1.1.0"' in text and "scripts" not in text and '"name": "demo"' in text
    out = capsys.readouterr().out
    assert "SET .keywords[9] = 1 FAILED: .keywords[9] is out of range" in out
    assert "strings need double quotes" in out
    assert (proj / ".xtr" / "backup" / "package.json.rpterr").exists()


def test_all_failures_leave_the_bytes_alone(proj):
    before = (proj / "pom.xml").read_bytes()
    results = apply("--- a/pom.xml\n! SET //version = 9\n! SET /nope = 1\n")
    assert statuses(results) == ["FAILED", "FAILED"]
    assert (proj / "pom.xml").read_bytes() == before


def test_a_bug_in_the_editor_fails_the_directive_and_not_the_run(proj, monkeypatch, capsys):
    def boom(*_args):
        raise IndexError("off by one")

    monkeypatch.setattr(structedit, "edit", boom)
    results = apply('--- a/package.json\n! SET .a = 1\n--- a/pom.xml\n! DEL /project/x\n')
    assert statuses(results) == ["FAILED", "FAILED"]
    assert "internal error (IndexError: off by one); nothing was changed" in capsys.readouterr().out
    assert (proj / "package.json").read_text() == PACKAGE


def test_missing_file_fails(proj, capsys):
    results = apply("--- a/nope.json\n! SET .a = 1\n")
    assert statuses(results) == ["FAILED"]
    assert "file does not exist" in capsys.readouterr().out


def test_line_endings_and_bom_are_not_touched(proj):
    raw = b'\xef\xbb\xbf{\r\n  "a": 1\r\n}\r\n'
    (proj / "crlf.json").write_bytes(raw)
    apply("--- a/crlf.json\n! SET .a = 2\n! SET .b = 3\n")
    assert (proj / "crlf.json").read_bytes() == b'\xef\xbb\xbf{\r\n  "a": 2,\r\n  "b": 3\r\n}\r\n'


def test_a_file_in_another_encoding_keeps_it(proj):
    raw = '<?xml version="1.0" encoding="ISO-8859-1"?>\n<a><b>é</b><c>x</c></a>\n'.encode("latin-1")
    (proj / "l1.xml").write_bytes(raw)
    apply("--- a/l1.xml\n! SET /a/c = ü\n")
    assert (proj / "l1.xml").read_bytes() == raw.replace(b"<c>x</c>", b"<c>\xfc</c>")


# --- with the rest of a patch --------------------------------------------


def test_directives_run_after_the_files_hunks(proj):
    """The hunk is written against the file as it is; SET then sees its result."""
    results = apply(
        "--- a/package.json\n"
        '! SET .scripts.test = "jest"\n'
        "<<<<\n"
        '    "build": "tsc"\n'
        "====\n"
        '    "build": "tsc -p ."\n'
        ">>>>\n"
    )
    assert statuses(results) == ["APPLIED", "APPLIED"]
    assert '"build": "tsc -p .",\n    "test": "jest"\n' in (proj / "package.json").read_text()


def test_a_created_file_can_be_edited_in_the_same_patch(proj):
    results = apply('--- a/new.json\n<<<<\n====\n{}\n>>>>\n! SET .a = 1\n')
    assert statuses(results) == ["APPLIED", "APPLIED"]
    assert (proj / "new.json").read_text() == '{\n  "a": 1\n}\n'


def test_structured_edits_run_before_replace(proj):
    results = apply(
        "--- a/package.json\n"
        "! REPLACE demo => renamed\n"
        '! SET .description = "the demo package"\n'
    )
    assert statuses(results) == ["APPLIED", "APPLIED"]
    text = (proj / "package.json").read_text()
    assert '"name": "renamed"' in text and '"description": "the renamed package"' in text


def test_annotation_becomes_the_label(proj):
    results = apply('--- a/package.json\n@ Bump the version\n! SET .version = "2.0.0"\n! DEL .name\n')
    assert results[0]["items"] == [
        {"label": "Bump the version", "auto": False, "status": "APPLIED"},
        {"label": "DEL .name", "auto": True, "status": "APPLIED"},
    ]


# --- revert --------------------------------------------------------------


def test_revert_restores_the_file(proj):
    apply('--- a/package.json\n! SET .version = "9.9.9"\n! DEL .scripts\n')
    assert (proj / "package.json").read_text() != PACKAGE
    revert_file("package.json")
    assert (proj / "package.json").read_text() == PACKAGE


def test_revert_restores_hunks_and_directives_together(proj):
    apply(
        "--- a/pom.xml\n"
        "<<<<\n      <version>4.12</version>\n====\n      <version>4.13</version>\n>>>>\n"
        "! SET /project/version = 2.0.0\n"
    )
    assert (proj / "pom.xml").read_text() != POM
    revert_file("pom.xml")
    assert (proj / "pom.xml").read_text() == POM


def test_cli_applies_and_reverts(proj, monkeypatch):
    (proj / "p.patch").write_text('--- a/package.json\n! SET .version = "1.1.0"\n')
    monkeypatch.setattr(sys, "argv", ["xtrpatch", "p.patch"])
    with pytest.raises(SystemExit) as done:
        repatch.main()
    assert done.value.code == 0
    assert '"version": "1.1.0"' in (proj / "package.json").read_text()

    monkeypatch.setattr(sys, "argv", ["xtrpatch", "--revert", "p.patch"])
    with pytest.raises(SystemExit):
        repatch.main()
    assert (proj / "package.json").read_text() == PACKAGE


# --- which format a file is ----------------------------------------------


@pytest.mark.parametrize(
    "name, data, fmt",
    [
        ("package.json", b'{"a": 1}', "json"),
        (".babelrc", b'  \n{"a": 1}', "json"),
        ("composer.lock", b"[1]", "json"),
        ("tsconfig.json", b'// comment first\n{"a": 1}', "json"),
        ("bom.json", b'\xef\xbb\xbf{"a": 1}', "json"),
        ("pom.xml", b"<project/>", "xml"),
        ("app.csproj", b'<?xml version="1.0"?>\n<Project/>', "xml"),
        ("icon.svg", b"\xef\xbb\xbf\n<svg/>", "xml"),
        ("data.json", b"<really-xml/>", "xml"),
    ],
)
def test_format_comes_from_the_content(name, data, fmt):
    assert detect_format(name, data) == fmt


@pytest.mark.parametrize(
    "name, data",
    [
        ("config.yaml", b"a: 1\n"),
        ("config.YML", b"a: 1\n"),
        (".github/workflows/ci.yml", b"name: CI\n"),
        # No first byte gives YAML away: these would pass for JSON by theirs.
        ("list.yaml", b"- 1\n- 2\n"),
        ("flow.yaml", b'{"a": 1}\n'),
        ("null.yml", b"null\n"),
        (".clang-format", b"BasedOnStyle: LLVM\n"),
        # A name that says nothing, and the `---` that opens many YAML files.
        ("manifest", b"---\nkind: Pod\n"),
        ("Chart.lock", b"\xef\xbb\xbf%YAML 1.2\n---\na: 1\n"),
    ],
)
def test_yaml_goes_by_the_name_or_the_opening_marker(name, data):
    assert detect_format(name, data) == "yaml"


@pytest.mark.parametrize(
    "name, data, says",
    [
        ("pyproject.toml", b"[a]\n", "TOML files are not supported yet"),
        ("setup.cfg", b"[a]\n", "INI files are not supported yet"),
        ("main.py", b"import os\n", "does not look like any of them"),
        ("empty.json", b"", "does not look like any of them"),
        ("wide.xml", "<a/>".encode("utf-16"), "UTF-16 files are not supported"),
        ("wide.yaml", "a: 1".encode("utf-16"), "UTF-16 files are not supported"),
    ],
)
def test_other_formats_are_named_in_the_refusal(name, data, says):
    with pytest.raises(EditError) as caught:
        detect_format(name, data)
    assert says in str(caught.value)


def test_unsupported_format_fails_the_directive_only(proj, capsys):
    (proj / "c.toml").write_text("a = 1\n")
    results = apply("--- a/c.toml\n! SET .a = 2\n! REPLACE a => b\n")
    assert statuses(results) == ["FAILED", "APPLIED"]
    assert "TOML files are not supported yet" in capsys.readouterr().out
    assert (proj / "c.toml").read_text() == "b = 1\n"


# --- YAML, which needs a package ------------------------------------------

COMPOSE = """\
services:
  web:
    image: nginx:1.27   # pinned
    ports:
      - "80:80"
"""


def test_ci_has_the_yaml_package():
    """
    The YAML tests skip where ruamel.yaml is missing, so that the suite still
    runs for someone who installed without the extra. On CI that would hide
    a whole format going untested, so there a missing package is a failure.
    """
    if os.environ.get("CI"):
        import ruamel.yaml  # noqa: F401


def test_yaml_directives_through_a_patch(proj, capsys):
    pytest.importorskip("ruamel.yaml")
    target = proj / "compose.yaml"
    target.write_bytes(COMPOSE.replace("\n", "\r\n").encode("utf-8"))
    patch = (
        "--- a/compose.yaml\n"
        "! SET .services.web.image = nginx:1.28\n"
        '! APPEND .services.web.ports = "443:443"\n'
        "! SET .services.db = {image: postgres:17, restart: always}\n"
        "! DEL .services.web.missing\n"
    )
    assert statuses(apply(patch)) == ["APPLIED", "APPLIED", "APPLIED", "SKIPPED"]
    assert target.read_bytes().decode("utf-8") == (
        "services:\r\n"
        "  web:\r\n"
        "    image: nginx:1.28   # pinned\r\n"
        "    ports:\r\n"
        '      - "80:80"\r\n'
        '      - "443:443"\r\n'
        "  db:\r\n"
        "    image: postgres:17\r\n"
        "    restart: always\r\n"
    )
    out = capsys.readouterr().out
    assert "[Already Absent]" in out

    # A revert undoes the lot, and the same patch twice finds nothing to do.
    assert revert_file("compose.yaml")
    assert target.read_bytes() == COMPOSE.replace("\n", "\r\n").encode("utf-8")
    assert statuses(apply(patch)) == ["APPLIED", "APPLIED", "APPLIED", "SKIPPED"]
    assert statuses(apply(patch)) == ["SKIPPED"] * 4


def test_a_yaml_directive_that_cannot_apply_leaves_the_others(proj, capsys):
    pytest.importorskip("ruamel.yaml")
    (proj / "c.yml").write_text("a: 1\nb: [x]\n", encoding="utf-8")
    results = apply("--- a/c.yml\n! SET .a.deeper = 2\n! APPEND .b = y\n")
    assert statuses(results) == ["FAILED", "APPLIED"]
    assert ".a is 1, not a mapping" in capsys.readouterr().out
    assert (proj / "c.yml").read_text(encoding="utf-8") == "a: 1\nb: [x, y]\n"


def test_without_the_yaml_package_the_directive_says_what_to_install(
    proj, capsys, monkeypatch
):
    """Nothing else in a patch depends on the package: only this directive fails."""
    monkeypatch.setitem(sys.modules, "ruamel.yaml", None)
    (proj / "c.yaml").write_text("a: 1\n", encoding="utf-8")
    results = apply(
        "--- a/c.yaml\n! SET .a = 2\n"
        '--- a/package.json\n! SET .version = "1.0.1"\n'
    )
    assert statuses(results) == ["FAILED", "APPLIED"]
    assert 'pip install "xtrshow[yaml]"' in capsys.readouterr().out
    assert (proj / "c.yaml").read_text(encoding="utf-8") == "a: 1\n"


def test_yaml_is_not_loaded_for_a_json_patch(proj):
    """The optional package costs nothing in a patch that has no YAML in it."""
    code = (
        "import sys\n"
        "from xtrshow.repatch import apply_changes, parse_multi_file_patch\n"
        "apply_changes(parse_multi_file_patch("
        "'--- a/package.json\\n! SET .version = \"2.0.0\"\\n'))\n"
        "assert 'xtrshow.jsonedit' in sys.modules\n"
        "assert 'xtrshow.yamledit' not in sys.modules\n"
        "assert 'ruamel.yaml' not in sys.modules\n"
    )
    import subprocess

    done = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(Path(repatch.__file__).parent.parent)},
    )
    assert done.returncode == 0, done.stderr


def test_json_that_is_not_utf8_is_refused():
    with pytest.raises(EditError) as caught:
        structedit.edit("f.json", b'{"a": "\xe9"}', "set", ".a", "1")
    assert "not valid UTF-8" in str(caught.value)


def test_the_json_and_xml_readers_load_only_when_a_directive_needs_them(proj):
    """A patch without these directives must not pay for them. See repatch.py."""
    import subprocess

    code = (
        "import sys; from xtrshow import repatch; "
        "repatch.apply_changes(repatch.parse_multi_file_patch("
        "'--- a/package.json\\n! REPLACE demo => other\\n')); "
        "print([m for m in ('xtrshow.structedit', 'xtrshow.jsonedit', "
        "'xtrshow.xmledit', 'xml.parsers.expat') if m in sys.modules])"
    )
    # UTF-8 mode: the status lines carry emoji, and this calls apply_changes
    # directly, without the entry point that makes a Windows pipe UTF-8.
    done = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code], capture_output=True, encoding="utf-8"
    )
    assert done.stdout.strip().splitlines()[-1] == "[]", done.stdout + done.stderr


# --- the file around the edit --------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_files_mode_is_kept(proj):
    os.chmod(proj / "package.json", 0o640)
    apply('--- a/package.json\n! SET .version = "2.0.0"\n')
    assert stat.S_IMODE(os.stat(proj / "package.json").st_mode) == 0o640


def test_a_write_that_fails_is_reported_and_counted(proj, monkeypatch, capsys):
    real_open = open

    def refuse_writes(path, mode="r", *args, **kwargs):
        if mode == "wb" and str(path) == "package.json":
            raise PermissionError(13, "Permission denied")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse_writes)
    results = apply('--- a/package.json\n! SET .version = "2.0.0"\n! DEL .nope\n')
    assert statuses(results) == ["FAILED", "SKIPPED"]
    assert "FAILED TO WRITE" in capsys.readouterr().out
    assert (proj / "package.json").read_text() == PACKAGE


def test_an_edit_made_outside_xtrpatch_is_noticed_before_the_next_one(proj, capsys):
    apply('--- a/package.json\n! SET .version = "1.1.0"\n')
    capsys.readouterr()
    apply('--- a/package.json\n! SET .version = "1.2.0"\n')
    assert "modified externally" not in capsys.readouterr().out

    text = (proj / "package.json").read_text()
    (proj / "package.json").write_text(text.replace("demo", "edited by hand"))
    apply('--- a/package.json\n! SET .version = "1.3.0"\n')
    assert "package.json has been modified externally" in capsys.readouterr().out


def test_a_patch_without_a_header_takes_its_target_from_the_command_line(proj, monkeypatch):
    (proj / "p.patch").write_text('! SET .version = "1.1.0"\n! APPEND .keywords = "cli"\n')
    monkeypatch.setattr(sys, "argv", ["xtrpatch", "package.json", "p.patch"])
    with pytest.raises(SystemExit) as done:
        repatch.main()
    assert done.value.code == 0
    text = (proj / "package.json").read_text()
    assert '"version": "1.1.0"' in text and '["a", "b", "cli"]' in text


def test_directives_and_chmod_in_one_file(proj):
    results = apply('--- a/package.json\n! CHMOD 600\n! SET .private = true\n')
    assert statuses(results) == ["APPLIED", "APPLIED"]
    assert '"private": true' in (proj / "package.json").read_text()
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(proj / "package.json").st_mode) == 0o600


# --- what the documentation tells a model to write ------------------------


def _fenced_examples(markdown, fence):
    """The bodies of every block opened and closed by `fence` on its own line."""
    blocks, current = [], None
    for line in markdown.splitlines():
        if line.strip() == fence or (current is None and line.strip() == fence + "text"):
            if current is None:
                current = []
            else:
                blocks.append("\n".join(current) + "\n")
                current = None
        elif current is not None:
            current.append(line)
    return blocks


def test_the_prompts_worked_example_parses_to_the_directives_it_shows():
    """
    The prompt is the only specification a model ever sees. If its example
    stops parsing the way it reads, every patch written from it is wrong.
    """
    prompt = (Path(repatch.__file__).parent / "assets" / "llm_prompt.md").read_text(
        encoding="utf-8"
    )
    examples = [b for b in _fenced_examples(prompt, "````") if "package.json" in b]
    assert len(examples) == 1
    changes = parse_multi_file_patch(examples[0])
    assert [(op["op"], op["path"], op["value"]) for op in changes["package.json"]] == [
        ("set", ".version", '"1.1.0"'),
        ("set", ".scripts.lint", '"eslint ."'),
        ("append", ".keywords", '"cli"'),
    ]
    assert changes["package.json"][0]["annotation"] == "Bump to 1.1.0 and add a lint script"


WORKFLOW = """\
name: CI
on: [push, pull_request]

jobs:
  test:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        python-version: ["3.11", "3.12"]
    steps:
      - uses: actions/checkout@v4
      - name: Run tests
        run: pytest tests/
"""


def test_the_guides_example_applies_as_written(proj):
    """The first example in the Getting Started section, run for real."""
    guide = (Path(__file__).resolve().parent.parent / "doc" / "GETTING_STARTED.md").read_text(
        encoding="utf-8"
    )
    section = guide.split("### Structured Edits", 1)[1]
    example = _fenced_examples(section, "```")[0]
    (proj / "package.json").write_text(PACKAGE.replace('"build": "tsc"', '"build": "tsc",\n    "prepublish": "x"'))
    (proj / "pom.xml").write_text(
        POM.replace("<artifactId>junit</artifactId>", "<groupId>junit</groupId>\n      <artifactId>junit</artifactId>")
    )
    workflow = proj / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW)
    try:
        import ruamel.yaml  # noqa: F401
    except ImportError:
        # The YAML part needs the optional package; the rest never does.
        yaml_part = ["FAILED"] * 2
    else:
        yaml_part = ["APPLIED"] * 2
    results = apply(example)
    assert statuses(results) == ["APPLIED"] * 6 + yaml_part
    package = (proj / "package.json").read_text()
    assert '"lint": "eslint ."' in package and "prepublish" not in package
    pom = (proj / "pom.xml").read_text()
    assert "<version>4.13.2</version>" in pom and "<artifactId>mockito-core</artifactId>" in pom
    if yaml_part == ["APPLIED"] * 2:
        assert workflow.read_text() == WORKFLOW.replace(
            '"3.12"]', '"3.12", "3.13"]'
        ) + "      - name: Lint\n        run: ruff check .\n"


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
