# ./tests/test_portability.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
What must not depend on the machine: text encoding, line endings, paths.

Most of this was found by the first run of the suite on Windows. Where a
Windows behaviour can be reproduced elsewhere (a default encoding that is not
UTF-8, a CRLF file, Windows path rules) the test does that, so it guards the
fix on every platform and not only in the Windows job.
"""
import ast
import ntpath
import os
import posixpath
import subprocess
import sys
import time
from pathlib import Path

import pytest

import xtrshow
from xtrshow import cli, repatch
from xtrshow.repatch import apply_changes, parse_multi_file_patch, revert_file

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path(xtrshow.__file__).parent


@pytest.fixture
def proj(tmp_path, monkeypatch):
    d = tmp_path / "proj"
    d.mkdir()
    monkeypatch.chdir(d)
    return d


def apply(patch):
    return apply_changes(parse_multi_file_patch(patch))


def statuses(results):
    return [i["status"] for r in results for i in r["items"]]


HUNK = "--- a/f.py\n<<<<\nb = 2\n====\nb = 20\n>>>>\n"


# --- line endings ---------------------------------------------------------


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_hunk_keeps_the_files_line_endings(proj, newline):
    """
    A one-line patch changes one line. Written back with the platform's line
    ending, a CRLF file came out LF on Linux and an LF file CRLF on Windows.
    """
    before = "a = 1\nb = 2\nc = 3\n".replace("\n", newline).encode()
    (proj / "f.py").write_bytes(before)
    assert statuses(apply(HUNK)) == ["APPLIED"]
    assert (proj / "f.py").read_bytes() == before.replace(b"b = 2", b"b = 20")


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_added_lines_get_the_files_line_ending(proj, newline):
    (proj / "f.py").write_bytes("a = 1\nb = 2\n".replace("\n", newline).encode())
    apply("--- a/f.py\n<<<<\nb = 2\n====\nb = 2\nc = 3\nd = 4\n>>>>\n")
    expected = "a = 1\nb = 2\nc = 3\nd = 4\n".replace("\n", newline).encode()
    assert (proj / "f.py").read_bytes() == expected


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_rewritten_file_keeps_the_line_endings_it_had(proj, newline):
    (proj / "f.py").write_bytes("old = 1\nold = 2\n".replace("\n", newline).encode())
    results = apply("--- a/f.py\n! DELETE FILE\n<<<<\n====\nnew = 1\nnew = 2\nnew = 3\n>>>>\n")
    assert statuses(results) == ["APPLIED"]
    expected = "new = 1\nnew = 2\nnew = 3\n".replace("\n", newline).encode()
    assert (proj / "f.py").read_bytes() == expected


def test_mixed_line_endings_settle_on_the_majority(proj):
    """No worse than before: such a file already came out with one ending."""
    (proj / "f.py").write_bytes(b"a = 1\r\nb = 2\r\nc = 3\n")
    apply(HUNK)
    assert (proj / "f.py").read_bytes() == b"a = 1\r\nb = 20\r\nc = 3\r\n"


def test_a_file_with_no_line_break_takes_the_platforms(proj):
    (proj / "f.py").write_bytes(b"b = 2")
    apply("--- a/f.py\n<<<<\nb = 2\n====\nb = 20\nc = 3\n>>>>\n")
    assert (proj / "f.py").read_bytes() == f"b = 20{os.linesep}c = 3{os.linesep}".encode()


def test_revert_restores_the_line_endings_too(proj):
    before = b"a = 1\r\nb = 2\r\nc = 3\r\n"
    (proj / "f.py").write_bytes(before)
    apply(HUNK)
    revert_file("f.py")
    assert (proj / "f.py").read_bytes() == before


# --- text encoding --------------------------------------------------------


def _calls_without_an_encoding(path):
    """Text-mode open(), read_text() and write_text() calls that name no encoding."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name not in ("open", "read_text", "write_text"):
            continue
        if any(k.arg == "encoding" for k in node.keywords):
            continue
        if name == "open":
            mode = node.args[1] if len(node.args) > 1 else None
            mode = next((k.value for k in node.keywords if k.arg == "mode"), mode)
            if isinstance(mode, ast.Constant) and "b" in str(mode.value):
                continue
        found.append(f"{path.name}:{node.lineno}")
    return found


def test_every_text_file_is_opened_with_a_named_encoding():
    """
    The default is the platform's: UTF-8 on Linux and macOS, the ANSI code
    page (cp1252 for most) on Windows. Source files and patches are UTF-8, so
    a call that leaves it out reads "größe" as mojibake there and cannot
    write a status line with an emoji in it to a log at all.
    """
    missing = []
    for source in sorted(PACKAGE.glob("*.py")):
        missing += _calls_without_an_encoding(source)
    assert missing == []


def run_xtrpatch(args, cwd, env=None):
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT), **(env or {}))
    return subprocess.run(
        [sys.executable, "-m", "xtrshow.repatch"] + args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=120,
    )


# A default text encoding that is not UTF-8, on any platform: the C locale
# with Python's two UTF-8 rescues switched off gives ASCII on Linux and
# macOS, and Windows has its code page to begin with. The standard streams
# are pinned to UTF-8 so that this is about files, not about the terminal.
NOT_UTF8 = {
    "LC_ALL": "C",
    "LANG": "C",
    "PYTHONCOERCECLOCALE": "0",
    "PYTHONUTF8": "0",
    "PYTHONIOENCODING": "utf-8",
}

UNICODE_SOURCE = 'größe = 1\nlabel = "naïve → “done”"\n'
UNICODE_PATCH = (
    "--- a/m.py\n"
    "@ Größe verdoppeln\n"
    "<<<<\n"
    "größe = 1\n"
    "====\n"
    "größe = 2  # ✓ geprüft\n"
    ">>>>\n"
)


def test_files_are_utf8_whatever_the_default_encoding_is(proj):
    """
    Read, matched, written, logged and reverted as UTF-8. The closing quote
    is the byte 0x9D in UTF-8, which cp1252 cannot decode at all, so on
    Windows this file could not even be opened.
    """
    (proj / "m.py").write_bytes(UNICODE_SOURCE.encode("utf-8"))
    (proj / "p.patch").write_bytes(UNICODE_PATCH.encode("utf-8"))

    done = run_xtrpatch(["p.patch"], proj, env=NOT_UTF8)
    out = done.stdout.decode("utf-8")
    assert done.returncode == 0, out
    assert "Warning" not in out, out
    expected = UNICODE_SOURCE.replace("größe = 1", "größe = 2  # ✓ geprüft")
    assert (proj / "m.py").read_bytes().decode("utf-8").replace("\r\n", "\n") == expected

    log = proj / ".xtr" / "backup" / "m.py.out"
    assert "Größe verdoppeln" in log.read_bytes().decode("utf-8")

    done = run_xtrpatch(["--revert", "p.patch"], proj, env=NOT_UTF8)
    assert done.returncode == 0, done.stdout.decode("utf-8")
    assert (proj / "m.py").read_bytes() == UNICODE_SOURCE.encode("utf-8")


def test_status_lines_survive_a_pipe(proj):
    """
    Nothing pinned this time. A Windows pipe gets the ANSI code page, which
    has no emoji: the first status line used to end the run with a
    UnicodeEncodeError before anything was reported.
    """
    (proj / "f.py").write_bytes(b"a = 1\nb = 2\nc = 3\n")
    (proj / "p.patch").write_bytes(HUNK.encode("utf-8"))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    done = subprocess.run(
        [sys.executable, "-m", "xtrshow.repatch", "p.patch"],
        cwd=proj,
        env=dict(env, PYTHONPATH=str(REPO_ROOT)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=120,
    )
    out = done.stdout.decode("utf-8")
    assert done.returncode == 0, out
    assert "✅ SUCCESS" in out
    assert b"b = 20" in (proj / "f.py").read_bytes()


def test_a_patch_file_may_start_with_a_byte_order_mark(proj, monkeypatch, capsys):
    """Notepad saves one. It is not part of the first header line."""
    (proj / "f.py").write_bytes(b"a = 1\nb = 2\nc = 3\n")
    (proj / "p.patch").write_bytes(b"\xef\xbb\xbf" + HUNK.encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["xtrpatch", "p.patch"])
    with pytest.raises(SystemExit) as done:
        repatch.main()
    assert done.value.code == 0
    assert "SUCCESS" in capsys.readouterr().out
    assert b"b = 20" in (proj / "f.py").read_bytes()


def _patch_as(proj, monkeypatch, capsys, raw):
    """Run xtrpatch on a patch file with these bytes; return what it printed."""
    (proj / "f.py").write_bytes(b"a = 1\nb = 2\nc = 3\n")
    (proj / "p.patch").write_bytes(raw)
    monkeypatch.setattr(sys, "argv", ["xtrpatch", "p.patch"])
    with pytest.raises(SystemExit) as done:
        repatch.main()
    out = capsys.readouterr().out
    assert done.value.code == 0, out
    assert (proj / "f.py").read_bytes() == b"a = 1\nb = 20\nc = 3\n"
    return out


COMMENTED = "--- a/f.py\n@ Größe ändern\n<<<<\nb = 2\n====\nb = 20\n>>>>\n"


def test_a_patch_file_saved_as_utf16_is_read(proj, monkeypatch, capsys):
    """What `>` and Out-File produce in Windows PowerShell 5."""
    raw = COMMENTED.replace("\n", "\r\n").encode("utf-16")
    assert raw.startswith((b"\xff\xfe", b"\xfe\xff"))
    assert "Größe ändern" in _patch_as(proj, monkeypatch, capsys, raw)


def test_a_patch_file_in_some_other_encoding_still_applies(proj, monkeypatch, capsys):
    """
    Saved in an ANSI code page. Where that is the locale's own encoding the
    comment reads correctly, as it did before; elsewhere its two letters are
    lost. Either way the block applies, and nothing stops with a traceback.
    """
    _patch_as(proj, monkeypatch, capsys, COMMENTED.encode("cp1252"))


# --- paths ----------------------------------------------------------------


def test_absolute_is_absolute_for_a_file_that_is_not_there(proj):
    """Path.resolve() leaves this one relative on Windows before Python 3.10."""
    assert xtrshow.absolute("gone/missing.py") == Path.cwd().resolve() / "gone" / "missing.py"
    assert xtrshow.absolute("missing.py").is_absolute()


def test_revert_brings_back_a_deleted_file(proj):
    (proj / "f.py").write_bytes(b"a = 1\n")
    assert statuses(apply("--- a/f.py\n! DELETE FILE\n")) == ["APPLIED"]
    assert not (proj / "f.py").exists()
    revert_file("f.py")
    assert (proj / "f.py").read_bytes() == b"a = 1\n"


@pytest.mark.parametrize(
    "flavour, path, expected",
    [
        (posixpath, "src/app/main.py", "src__app__main.py"),
        (posixpath, "/tmp/x/main.py", "__tmp__x__main.py"),
        (posixpath, "notes:draft.md", "notes:draft.md"),
        (ntpath, "src\\app\\main.py", "src__app__main.py"),
        (ntpath, "src/app/main.py", "src__app__main.py"),
        (ntpath, "C:\\Users\\me\\main.py", "C__Users__me__main.py"),
        (ntpath, "C:/Users/me/main.py", "C__Users__me__main.py"),
    ],
)
def test_flat_name(flavour, path, expected):
    assert cli.flat_name(path, flavour) == expected


# --- timestamps -----------------------------------------------------------


def test_a_reverted_file_counts_as_just_changed(proj):
    """
    Restored with the backup's old timestamp, the file looked older than
    anything built from the patched one, and git could miss the change.
    """
    target = proj / "f.py"
    target.write_bytes(b"a = 1\nb = 2\nc = 3\n")
    long_ago = time.time() - 10 * 365 * 24 * 3600
    os.utime(target, (long_ago, long_ago))

    apply(HUNK)
    before_revert = time.time()
    revert_file("f.py")

    assert target.read_bytes() == b"a = 1\nb = 2\nc = 3\n"
    # Two seconds of slack for file systems that keep coarse timestamps.
    assert target.stat().st_mtime >= before_revert - 2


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
