# ./tests/test_cli_prompt.py
# License: Apache-2.0 (disclaimer at bottom of file)
from unittest.mock import patch

from xtrshow import get_version
from xtrshow.cli import main, render_prompt


def test_prompt_output_includes_version(capsys):
    with patch("sys.argv", ["xtrshow", "--prompt"]):
        main()
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("# ")
    assert lines[1] == ""
    assert lines[2] == f"_xtrshow {get_version()}_"


def test_render_prompt_stamps_under_title():
    text = "# Title\n\nBody\n"
    assert render_prompt(text, "9.9.9") == "# Title\n\n_xtrshow 9.9.9_\n\nBody\n"


def test_render_prompt_without_title_prepends_stamp():
    assert render_prompt("Body\n", "9.9.9") == "_xtrshow 9.9.9_\n\nBody\n"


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
