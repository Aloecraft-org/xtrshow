# ./tests/test_history.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
.xtr/history and the bare `xtrpatch --revert` that reads it.

Every test runs xtrpatch's real entry point in a temporary directory. File
contents are written and compared as bytes, so the tests say the same thing
on Windows, where write_text would turn "\\n" into "\\r\\n".
"""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from xtrshow import repatch

A_PY = b"def foo():\n    pass\n\n\nx = 1\n"
B_PY = b"y = 1\n"

PATCH_FOO = """--- a/a.py
@ Add timeout to foo
<<<<
def foo():
====
def foo(timeout=30):
>>>>
"""

PATCH_X = """--- a/a.py
@ Set x to 2
<<<<
x = 1
====
x = 2
>>>>
"""

PATCH_Y = """--- a/b.py
@ Set y to 2
<<<<
y = 1
====
y = 2
>>>>
"""

# a.py: one hunk applies and one cannot. b.py: nothing applies.
PATCH_PARTIAL = PATCH_FOO + """
--- a/a.py
@ Rename handler
<<<<
def handler():
====
def handle():
>>>>

--- a/b.py
@ Nothing to find
<<<<
z = 9
====
z = 10
>>>>
"""


@pytest.fixture
def proj(tmp_path, monkeypatch):
    d = tmp_path / "proj"
    d.mkdir()
    (d / "a.py").write_bytes(A_PY)
    (d / "b.py").write_bytes(B_PY)
    monkeypatch.chdir(d)
    return d


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(*argv):
        monkeypatch.setattr(sys, "argv", ["xtrpatch"] + [str(a) for a in argv])
        capsys.readouterr()
        with pytest.raises(SystemExit) as exit_info:
            repatch.main()
        captured = capsys.readouterr()
        code = exit_info.value.code
        return (0 if code is None else code), captured.out + captured.err

    return _run


def scratch(text, name="scratch.patch"):
    """Paste a patch into the one scratch file, as Michael does."""
    Path(name).write_bytes(text.encode("utf-8"))
    return name


def history():
    lines = Path(".xtr/history").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


# --- the log -------------------------------------------------------------


def test_each_apply_adds_one_line(proj, run):
    run(scratch(PATCH_FOO + "\n" + PATCH_Y))
    entries = history()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["format"] == 1 and entry["id"] == 1 and entry["action"] == "apply"
    assert entry["patch"] == "scratch.patch"
    assert entry["patch_sha256"] == repatch._compute_checksum("scratch.patch")
    assert entry["time"].endswith("Z")
    by_path = {f["path"]: f for f in entry["files"]}
    assert set(by_path) == {"a.py", "b.py"}
    a = by_path["a.py"]
    assert a["before"] == repatch._compute_checksum(proj / ".xtr/backup/a.py.orig")
    assert a["after"] == repatch._compute_checksum("a.py")
    assert a["backup"] == ".xtr/backup/a.py.orig"
    assert a["items"] == [{"label": "Add timeout to foo", "auto": False, "status": "APPLIED"}]

    run(scratch(PATCH_X))
    entries = history()
    assert [e["id"] for e in entries] == [1, 2]
    assert entries[1]["files"][0]["backup"] == ".xtr/backup/a.py.1.orig"


def test_a_partial_apply_records_what_happened(proj, run):
    run(scratch(PATCH_PARTIAL))
    files = {f["path"]: f for f in history()[0]["files"]}
    assert [i["status"] for i in files["a.py"]["items"]] == ["APPLIED", "FAILED"]
    assert files["a.py"]["before"] != files["a.py"]["after"]
    assert [i["status"] for i in files["b.py"]["items"]] == ["FAILED"]
    assert files["b.py"]["before"] == files["b.py"]["after"]


def test_a_cut_off_last_line_does_not_break_the_log(proj, run, capsys):
    run(scratch(PATCH_FOO))
    with open(".xtr/history", "ab") as f:
        f.write(b'{"id": 2, "action": "ap')  # killed mid-write
    code, out = run(scratch(PATCH_X))
    assert code == 0
    assert "Warning: skipping unreadable line 2" in out
    raw = Path(".xtr/history").read_bytes().split(b"\n")
    assert json.loads(raw[2])["id"] == 2  # started on a line of its own
    code, out = run("--revert")
    assert code == 0
    assert (proj / "a.py").read_bytes() == A_PY.replace(b"foo()", b"foo(timeout=30)")


def test_the_history_is_utf8_json_lines(proj, run):
    # In a comment, not a file name: a C locale cannot name such a file.
    label = "Änderung für x ✓"
    run(scratch(PATCH_X.replace("Set x to 2", label)))
    text = Path(".xtr/history").read_bytes().decode("utf-8")
    assert label in text
    assert text.endswith("\n") and "\r" not in text


# --- bare --revert -------------------------------------------------------


def test_bare_revert_undoes_the_last_apply(proj, run):
    run(scratch(PATCH_FOO + "\n" + PATCH_Y))
    run(scratch(PATCH_X))  # same scratch file, new paste
    code, out = run("--revert")
    assert code == 0, out
    assert "Reverting #2, scratch.patch" in out
    assert (proj / "a.py").read_bytes() == A_PY.replace(b"foo()", b"foo(timeout=30)")
    assert (proj / "b.py").read_bytes() == b"y = 2\n"  # not part of #2

    code, out = run("--revert")  # and again: the one before
    assert code == 0, out
    assert "Reverting #1" in out
    assert (proj / "a.py").read_bytes() == A_PY
    assert (proj / "b.py").read_bytes() == B_PY

    code, out = run("--revert")
    assert code == 1
    assert "every apply in the history is already undone" in out


def test_revert_entries_are_logged(proj, run):
    run(scratch(PATCH_FOO))
    run("--revert")
    entry = history()[-1]
    assert entry["action"] == "revert" and entry["reverts"] == 1 and entry["complete"]
    (f,) = entry["files"]
    assert f["path"] == "a.py"
    assert f["after"] == repatch._compute_checksum("a.py")
    assert f["items"][0]["label"] == "Add timeout to foo"


def test_bare_revert_restores_only_what_a_partial_apply_changed(proj, run):
    run(scratch(PATCH_PARTIAL))
    # b.py was not changed by the apply, so later edits to it are not the
    # revert's business and must survive it.
    (proj / "b.py").write_bytes(b"y = 'mine'\n")
    code, out = run("--revert")
    assert code == 0, out
    assert (proj / "a.py").read_bytes() == A_PY
    assert (proj / "b.py").read_bytes() == b"y = 'mine'\n"
    assert "b.py" not in out


def test_bare_revert_refuses_when_a_file_changed_since(proj, run):
    run(scratch(PATCH_FOO + "\n" + PATCH_Y))
    edited = b"def foo(timeout=30):\n    return 'edited by hand'\n"
    (proj / "a.py").write_bytes(edited)
    code, out = run("--revert")
    assert code == 1
    assert "Not reverting #1" in out and "Nothing was changed" in out
    assert "a.py has changed since #1 was applied" in out
    # All or nothing: b.py, which is fine, is not reverted either.
    assert (proj / "a.py").read_bytes() == edited
    assert (proj / "b.py").read_bytes() == b"y = 2\n"
    assert history()[-1]["action"] == "apply"  # nothing logged


def test_bare_revert_refuses_when_the_backup_is_gone(proj, run):
    run(scratch(PATCH_FOO))
    (proj / ".xtr/backup/a.py.orig").unlink()
    code, out = run("--revert")
    assert code == 1
    assert "its backup .xtr/backup/a.py.orig is missing" in out


def test_bare_revert_refuses_when_the_backup_was_overwritten(proj, run):
    run(scratch(PATCH_FOO))
    (proj / ".xtr/backup/a.py.orig").write_bytes(b"something else\n")
    code, out = run("--revert")
    assert code == 1
    assert "does not match" in out
    assert b"timeout=30" in (proj / "a.py").read_bytes()


def test_bare_revert_removes_a_created_file_and_restores_a_deleted_one(proj, run):
    patch = """--- a/new.py
<<<<
====
created = True
>>>>

--- a/b.py
! DELETE FILE
"""
    run(scratch(patch))
    assert (proj / "new.py").exists() and not (proj / "b.py").exists()
    code, out = run("--revert")
    assert code == 0, out
    assert not (proj / "new.py").exists()
    assert (proj / "b.py").read_bytes() == B_PY


def test_bare_revert_refuses_a_deleted_file_that_came_back(proj, run):
    run(scratch("--- a/b.py\n! DELETE FILE\n"))
    (proj / "b.py").write_bytes(b"new b\n")
    code, out = run("--revert")
    assert code == 1
    assert "b.py was created again after #1 deleted it" in out
    assert (proj / "b.py").read_bytes() == b"new b\n"


def test_bare_revert_passes_over_an_apply_that_changed_nothing(proj, run):
    run(scratch(PATCH_FOO))
    run(scratch(PATCH_FOO))  # already applied: skipped, nothing changed
    code, out = run("--revert")
    assert code == 0, out
    assert "Passing over #2" in out
    assert (proj / "a.py").read_bytes() == A_PY


def test_bare_revert_with_no_history(proj, run):
    code, out = run("--revert")
    assert code == 1
    assert "no history" in out
    assert "xtrpatch --revert <file>" in out


def test_bare_revert_keeps_line_endings_and_bytes(proj, run):
    crlf = b"def foo():\r\n    pass\r\n\r\n\r\nx = 1\r\n"
    (proj / "a.py").write_bytes(crlf)
    run(scratch(PATCH_X))
    assert (proj / "a.py").read_bytes() == crlf.replace(b"x = 1", b"x = 2")
    run("--revert")
    assert (proj / "a.py").read_bytes() == crlf


def test_bare_revert_skips_a_file_already_put_back(proj, run):
    run(scratch(PATCH_FOO + "\n" + PATCH_Y))
    code, out = run("--revert", "a.py")  # the old way, one file
    assert code == 0
    assert (proj / "a.py").read_bytes() == A_PY
    code, out = run("--revert")
    assert code == 0, out
    assert "a.py is already as it was" in out
    assert (proj / "b.py").read_bytes() == B_PY


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_bare_revert_undoes_a_chmod(proj, run):
    os.chmod(proj / "a.py", 0o644)
    run(scratch("--- a/a.py\n! CHMOD 755\n"))
    assert stat.S_IMODE(os.stat(proj / "a.py").st_mode) == 0o755
    code, out = run("--revert")
    assert code == 0, out
    assert stat.S_IMODE(os.stat(proj / "a.py").st_mode) == 0o644


def test_a_file_outside_the_directory_is_logged_by_absolute_path(proj, run, tmp_path):
    outside = tmp_path / "elsewhere" / "c.py"
    outside.parent.mkdir()
    outside.write_bytes(b"x = 1\n")
    run(scratch(PATCH_X.replace("a.py", str(outside))))
    assert history()[0]["files"][0]["path"] == str(repatch.absolute(outside))
    code, out = run("--revert")
    assert code == 0, out
    assert outside.read_bytes() == b"x = 1\n"


# --- --revert <file> and --history ---------------------------------------


def test_revert_by_file_still_works_and_is_logged(proj, run):
    run(scratch(PATCH_FOO))
    code, out = run("--revert", "scratch.patch")
    assert code == 0
    assert (proj / "a.py").read_bytes() == A_PY
    entry = history()[-1]
    assert entry["action"] == "revert" and entry["reverts"] is None
    assert entry["files"][0]["path"] == "a.py"


def test_history_lists_recent_runs(proj, run):
    run(scratch(PATCH_PARTIAL))
    run("--revert")
    code, out = run("--history")
    assert code == 0
    assert "#1, scratch.patch" in out and "1 file(s) changed, 2 failed" in out
    assert "(reverted)" in out
    assert "revert #1" in out


def test_history_when_there_is_none(proj, run):
    code, out = run("--history")
    assert code == 0
    assert "No history" in out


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
