# ./tests/test_xmledit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""xmledit: set, delete and append in XML bytes, touching nothing else."""
import xml.etree.ElementTree as ET

import pytest

from xtrshow import xmledit
from xtrshow.structedit import EditError
from xtrshow.xmledit import parse_path

# Everything a reserializing library would lose or rewrite is in here: the
# declaration, a comment before the root, a default namespace, single-quoted
# attributes, an empty-element tag, and children written on one line.
POM = """<?xml version="1.0" encoding="UTF-8"?>
<!-- build file -->
<project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance'>
    <modelVersion>4.0.0</modelVersion>
    <version>1.0.0</version> <!-- ours -->
    <properties/>
    <dependencies>
        <dependency>
            <groupId>junit</groupId>
            <artifactId>junit</artifactId>
            <version>4.12</version>
        </dependency>
        <dependency>
            <groupId>org.slf4j</groupId>
            <artifactId>slf4j-api</artifactId>
            <version>1.7.0</version> <!-- pinned -->
        </dependency>
    </dependencies>
    <modules><module>a</module><module>b</module></modules>
    <server id="prod" port='80'/>
</project>
"""


def edit(doc, action, path, value=None, encoding="utf-8"):
    """Run one directive on a str document; str back, or None for no change."""
    out = xmledit.edit(doc.encode(encoding), action, path, value)
    return None if out is None else out.decode(encoding)


def error(doc, action, path, value=None):
    with pytest.raises(EditError) as caught:
        edit(doc, action, path, value)
    return str(caught.value)


# --- paths ---------------------------------------------------------------


def test_parse_path_reads_steps_tests_and_attribute():
    steps, attr, shown = parse_path(" //server[@id='prod'][2]/host[.=\"a]b\"]/@port ")
    assert shown == "//server[@id='prod'][2]/host[.=\"a]b\"]/@port"
    assert attr == "port"
    assert [(s.name, s.deep, s.tests) for s in steps] == [
        ("server", True, [("attr", "id", "prod"), ("position", 2)]),
        ("host", False, [("text", "a]b")]),
    ]


@pytest.mark.parametrize(
    "path",
    [
        "", "a/b", ".a.b", "/", "/a/", "/a//", "/a[", "/a[0]", "/a[x=]", "/a[=1]",
        "/@id", "/a/@id/b", "//@id", "/text()", "/a/text()/b", "/a[.]", "/a b",
        "/a[b and]", "/a[1 and b]", "/a[b or c]",
    ],
)
def test_bad_path_is_refused_with_an_example(path):
    with pytest.raises(EditError) as caught:
        parse_path(path)
    assert "XML paths look like /project/items/item[@id='a']/name" in str(caught.value)


def test_names_match_as_written_not_by_namespace():
    """A pom.xml declares a default namespace, and /project still means it."""
    assert edit(POM, "set", "/project/modelVersion", "4.0.1") == POM.replace(
        "4.0.0</modelVersion>", "4.0.1</modelVersion>"
    )
    doc = '<xsl:s xmlns:xsl="u"><xsl:t match="a"/><xsl:t match="b"/></xsl:s>'
    assert edit(doc, "set", "//xsl:t[@match='b']/@mode", "m") == doc.replace(
        'match="b"', 'match="b" mode="m"'
    )


@pytest.mark.parametrize(
    "path",
    [
        "/project/dependencies/dependency[2]/version",
        "/project/dependencies/dependency[last()]/version",
        "//dependency[artifactId='slf4j-api']/version",
        "//dependency[groupId='org.slf4j'][artifactId]/version",
        "//dependency[version='1.7.0']/version",
        "//dependency[groupId='org.slf4j' and artifactId='slf4j-api']/version",
        "//dependency[ artifactId = \"slf4j-api\" and version ]/version",
        "//version[.='1.7.0']",
        "//version[text()='1.7.0']",
        "/project/*[4]/*[2]/version",
        "/project/dependencies/dependency[2]/version/text()",
    ],
)
def test_ways_to_name_one_element(path):
    assert edit(POM, "set", path, "2.0.0") == POM.replace("1.7.0", "2.0.0")


def test_and_inside_a_quoted_value_is_text():
    doc = "<a><b>x</b><b>this and that</b></a>"
    assert edit(doc, "set", "/a/b[.='this and that']", "y") == doc.replace(
        "this and that", "y"
    )
    steps, _attr, _shown = parse_path("/a/b[@k='p and q' and c]")
    assert steps[1].tests == [("attr", "k", "p and q"), ("child", "c", None)]


def test_position_counts_among_siblings_as_xpath_does():
    doc = "<a><g><i>1</i><i>2</i></g><g><i>3</i></g></a>"
    assert "matches 2 elements" in error(doc, "set", "//i[1]", "x")
    assert edit(doc, "set", "//g[2]/i[1]", "x") == doc.replace("<i>3</i>", "<i>x</i>")


def test_a_path_that_matches_several_elements_is_refused():
    message = error(POM, "set", "//version", "9")
    assert "//version matches 3 elements" in message
    assert "matches 2 elements" in error(POM, "del", "//dependency")
    assert "matches 2 elements" in error(POM, "append", "//dependency", "<scope>x</scope>")


# --- SET: text -----------------------------------------------------------


def test_set_changes_only_the_text():
    out = edit(POM, "set", "/project/version", "1.1.0")
    assert out == POM.replace("<version>1.0.0</version>", "<version>1.1.0</version>")


def test_set_of_the_same_text_is_a_no_op():
    assert edit(POM, "set", "/project/version", "1.0.0") is None
    assert edit(POM, "set", "/project/properties", "") is None


def test_set_escapes_what_xml_needs_escaped():
    out = edit("<a><b>x</b></a>", "set", "/a/b", "1 < 2 && 3 > 2")
    assert out == "<a><b>1 &lt; 2 &amp;&amp; 3 &gt; 2</b></a>"
    assert edit(out, "set", "/a/b", "1 < 2 && 3 > 2") is None


def test_quotes_around_the_value_are_dropped():
    assert edit("<a><b>x</b></a>", "set", "/a/b", '"1.2"') == "<a><b>1.2</b></a>"
    assert edit("<a><b>x</b></a>", "set", "/a/b", "'1.2'") == "<a><b>1.2</b></a>"
    assert edit("<a><b>x</b></a>", "set", "/a/b", '" padded "') == "<a><b> padded </b></a>"
    assert edit("<a><b>x</b></a>", "set", "/a/b", '""') == "<a><b></b></a>"
    assert edit("<a><b>x</b></a>", "set", "/a/b", "\"it's\"") == "<a><b>it's</b></a>"


def test_set_opens_up_an_empty_element_tag():
    assert edit('<a><b k="1"   />\n</a>', "set", "/a/b", "y") == '<a><b k="1">y</b>\n</a>'


def test_set_replaces_cdata_and_recognises_its_text():
    doc = "<a><b><![CDATA[x<y]]></b></a>"
    assert edit(doc, "set", "/a/b", "x<y") is None
    assert edit(doc, "set", "/a/b", "z") == "<a><b>z</b></a>"


def test_set_refuses_an_element_with_children():
    message = error(POM, "set", "/project/dependencies", "x")
    assert "has child elements" in message


def test_set_by_the_value_it_changes_still_verifies():
    """The path stops matching once the SET has worked. That is not a failure."""
    doc = "<a><d><v>1</v></d><d><v>2</v></d></a>"
    assert edit(doc, "set", "//d[v='2']/v", "3") == doc.replace("<v>2</v>", "<v>3</v>")


def test_set_in_a_declared_single_byte_encoding():
    doc = '<?xml version="1.0" encoding="ISO-8859-1"?>\n<a><b>é</b></a>'
    out = xmledit.edit(doc.encode("latin-1"), "set", "/a/b", "ü €")
    # ü exists in Latin-1; the euro sign does not, and becomes a reference.
    assert out == doc.replace("é", "ü &#8364;").encode("latin-1")
    assert xmledit.edit(out, "set", "/a/b", "ü €") is None


# --- SET: attributes -----------------------------------------------------


def test_set_attribute_keeps_its_quote_style():
    assert edit(POM, "set", "/project/server/@port", "8080") == POM.replace(
        "port='80'", "port='8080'"
    )
    assert edit(POM, "set", "/project/server/@id", "it's") == POM.replace(
        'id="prod"', 'id="it\'s"'
    )
    assert edit(POM, "set", "/project/server/@port", "it's") == POM.replace(
        "port='80'", "port='it&apos;s'"
    )


def test_set_attribute_adds_it_after_the_others():
    assert edit(POM, "set", "/project/server/@host", 'a "b" <c> &') == POM.replace(
        "port='80'/>", "port='80' host=\"a &quot;b&quot; &lt;c> &amp;\"/>"
    )
    assert edit(POM, "set", "/project/version/@x", "1") == POM.replace(
        "<version>1.0.0", '<version x="1">1.0.0'
    )


def test_set_attribute_of_the_same_value_is_a_no_op():
    assert edit(POM, "set", "/project/server/@port", "80") is None
    assert edit(POM, "set", "/project/server/@port", '"80"') is None


def test_set_attribute_by_the_value_it_changes():
    doc = '<a><d k="1"/><d k="2"/></a>'
    assert edit(doc, "set", "//d[@k='2']/@k", "3") == '<a><d k="1"/><d k="3"/></a>'


def test_set_attribute_on_a_missing_element_is_refused():
    assert "/project/nope does not exist" in error(POM, "set", "/project/nope/@a", "x")


# --- SET: something that is not there yet ---------------------------------


def test_set_creates_the_element_as_the_last_child():
    out = edit(POM, "set", "/project/name", "demo")
    assert out == POM.replace(
        "port='80'/>\n", "port='80'/>\n    <name>demo</name>\n"
    )


def test_set_creates_the_elements_on_the_way():
    out = edit(POM, "set", "/project/build/finalName", "app")
    assert out == POM.replace(
        "port='80'/>\n",
        "port='80'/>\n    <build>\n        <finalName>app</finalName>\n    </build>\n",
    )


def test_set_into_an_empty_element_tag_makes_a_block():
    out = edit(POM, "set", "/project/properties/java.version", "17")
    assert out == POM.replace(
        "<properties/>",
        "<properties>\n        <java.version>17</java.version>\n    </properties>",
    )


def test_set_into_an_inline_element_stays_inline():
    assert edit("<a><b/></a>", "set", "/a/b/c", "x") == "<a><b><c>x</c></b></a>"


def test_set_into_an_empty_root():
    assert edit("<a/>\n", "set", "/a/b/c", "x") == "<a>\n  <b>\n    <c>x</c>\n  </b>\n</a>\n"


def test_set_cannot_create_what_it_cannot_place():
    assert "the root element is <project>" in error(POM, "set", "/proj/version", "x")
    assert "does not exist" in error(POM, "set", "/project/nope[2]", "x")
    assert "does not exist" in error(POM, "set", "/project//nope", "x")
    message = error(POM, "set", "//dependency/scope", "test")
    assert "//dependency matches 2 elements" in message


# --- APPEND --------------------------------------------------------------


def test_append_opens_a_one_line_value_into_the_files_layout():
    value = (
        "<dependency><groupId>g</groupId><artifactId>a</artifactId>"
        "<exclusions><exclusion>x</exclusion></exclusions></dependency>"
    )
    out = edit(POM, "append", "/project/dependencies", value)
    assert out == POM.replace(
        "        </dependency>\n    </dependencies>",
        """        </dependency>
        <dependency>
            <groupId>g</groupId>
            <artifactId>a</artifactId>
            <exclusions>
                <exclusion>x</exclusion>
            </exclusions>
        </dependency>
    </dependencies>""",
    )


def test_append_goes_below_a_comment_on_the_last_childs_line():
    out = edit(POM, "append", "/project/dependencies/dependency[2]", "<scope>test</scope>")
    assert out == POM.replace(
        "<!-- pinned -->\n", "<!-- pinned -->\n            <scope>test</scope>\n"
    )


def test_append_to_inline_children_stays_inline():
    out = edit(POM, "append", "/project/modules", "<module>c</module>")
    assert out == POM.replace("<module>b</module>", "<module>b</module><module>c</module>")


def test_append_several_elements_at_once():
    out = edit(POM, "append", "/project/properties", "<a>1</a><b>2</b>")
    assert out == POM.replace(
        "<properties/>", "<properties>\n        <a>1</a>\n        <b>2</b>\n    </properties>"
    )


def test_append_of_an_element_already_there_is_a_no_op():
    assert edit(POM, "append", "/project/modules", "<module>a</module>") is None
    spaced = (
        "<dependency> <groupId>junit</groupId>  <artifactId>junit</artifactId>"
        "<version>4.12</version> </dependency>"
    )
    assert edit(POM, "append", "/project/dependencies", spaced) is None


def test_append_adds_only_what_is_missing():
    out = edit(POM, "append", "/project/modules", "<module>a</module><module>c</module>")
    assert out == POM.replace("<module>b</module>", "<module>b</module><module>c</module>")


def test_append_twice_adds_once():
    once = edit(POM, "append", "/project/modules", "<module>c</module>")
    assert edit(once, "append", "/project/modules", "<module>c</module>") is None


def test_append_creates_the_parent():
    out = edit(POM, "append", "/project/profiles", "<profile><id>ci</id></profile>")
    assert out == POM.replace(
        "port='80'/>\n",
        "port='80'/>\n    <profiles>\n        <profile>\n            <id>ci</id>\n"
        "        </profile>\n    </profiles>\n",
    )


def test_append_text():
    out = edit(POM, "append", "/project/version", "-SNAPSHOT")
    assert out == POM.replace("1.0.0</version>", "1.0.0-SNAPSHOT</version>")
    assert edit(out, "append", "/project/version", "-SNAPSHOT") is None


def test_append_keeps_mixed_content_as_written():
    value = "<p>one <b>two</b> three</p>"
    assert edit("<a>\n  <p>x</p>\n</a>\n", "append", "/a", value) == (
        "<a>\n  <p>x</p>\n  <p>one <b>two</b> three</p>\n</a>\n"
    )


@pytest.mark.parametrize("value", ["", "<a>", "<a></b>", "<a/></x><x>", "a & b", "<a b=1/>"])
def test_append_value_has_to_be_well_formed(value):
    message = error(POM, "append", "/project/modules", value)
    assert "XML" in message


def test_append_to_an_attribute_is_refused():
    assert "names an attribute" in error(POM, "append", "/project/server/@id", "<a/>")


# --- DEL -----------------------------------------------------------------


def test_del_takes_the_elements_lines():
    out = edit(POM, "del", "//dependency[artifactId='junit']")
    assert out == POM.replace(
        """        <dependency>
            <groupId>junit</groupId>
            <artifactId>junit</artifactId>
            <version>4.12</version>
        </dependency>
""",
        "",
    )


def test_del_takes_the_comment_at_the_end_of_its_line():
    out = edit(POM, "del", "/project/version")
    assert out == POM.replace("    <version>1.0.0</version> <!-- ours -->\n", "")


def test_del_of_an_inline_element_takes_just_the_element():
    out = edit(POM, "del", "/project/modules/module[1]")
    assert out == POM.replace("<module>a</module>", "")


def test_del_attribute():
    assert edit(POM, "del", "/project/server/@id") == POM.replace(' id="prod"', "")
    assert edit(POM, "del", "/project/server/@port") == POM.replace(" port='80'", "")


def test_del_of_something_absent_is_a_no_op():
    assert edit(POM, "del", "/project/nope") is None
    assert edit(POM, "del", "/project/nope/deeper[3]") is None
    assert edit(POM, "del", "/project/server/@nope") is None
    assert edit(POM, "del", "/project/nope/@id") is None


def test_del_of_the_root_is_refused():
    assert "! DELETE FILE" in error(POM, "del", "/project")


# --- bytes that are not this module's to change ---------------------------


def test_crlf_files_get_crlf_additions():
    doc = "<a>\r\n  <b>1</b>\r\n</a>\r\n"
    out = edit(doc, "append", "/a", "<c><d>2</d></c>")
    assert out == "<a>\r\n  <b>1</b>\r\n  <c>\r\n    <d>2</d>\r\n  </c>\r\n</a>\r\n"
    assert edit(out, "del", "/a/c") == doc


def test_a_byte_order_mark_is_left_in_place():
    doc = "﻿<a>\n  <b>1</b>\n</a>\n"
    assert edit(doc, "set", "/a/b", "2") == doc.replace("1", "2")
    assert edit("﻿<a/>", "set", "/a/b", "x") == "﻿<a>\n  <b>x</b>\n</a>"


@pytest.mark.parametrize("unit", ["  ", "    ", "\t"])
def test_new_elements_use_the_files_indentation(unit):
    doc = "<a>\n%s<b>\n%s%s<c/>\n%s</b>\n</a>\n" % (unit, unit, unit, unit)
    out = edit(doc, "append", "/a", "<d><e/></d>")
    assert out == doc.replace("</b>\n", "</b>\n%s<d>\n%s%s<e/>\n%s</d>\n" % ((unit,) * 4))


@pytest.mark.parametrize(
    "action, path, value",
    [
        ("set", "/project/version", "2"),
        ("set", "/project/server/@port", "81"),
        ("set", "/project/build/dir", "out"),
        ("append", "/project/dependencies", "<dependency><artifactId>z</artifactId></dependency>"),
        ("append", "/project/modules", "<module>z</module>"),
        ("del", "/project/properties", None),
        ("del", "//dependency[1]", None),
    ],
)
def test_everything_outside_the_edit_survives(action, path, value):
    """What ElementTree would have dropped or rewritten is still there."""
    out = edit(POM, action, path, value)
    assert out.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!-- build file -->\n')
    assert 'xmlns="http://maven.apache.org/POM/4.0.0"' in out
    assert "xmlns:xsi='http://www.w3.org/2001/XMLSchema-instance'" in out
    assert "ns0" not in out and out.endswith("</project>\n")
    ET.fromstring(out.encode("utf-8"))


# --- not XML this module will touch --------------------------------------


@pytest.mark.parametrize("doc", ["<a><b>x</b>", "<a></b>", "<a>&nope;</a>", "<a/><b/>"])
def test_broken_xml_is_refused(doc):
    assert error(doc, "set", "/a/b", "y").startswith("not well-formed XML:")


def test_elements_that_come_out_of_entities_are_refused():
    doc = '<!DOCTYPE a [<!ENTITY e "<b>x</b>">]><a>&e;</a>'
    assert "entities is not supported" in error(doc, "set", "/a/b", "y")


def test_utf16_is_refused():
    doc = '<?xml version="1.0" encoding="UTF-16"?><a><b>x</b></a>'.encode("utf-16")
    with pytest.raises(EditError):
        xmledit.edit(doc, "set", "/a/b", "y")


def test_attributes_a_dtd_defaults_are_not_mistaken_for_written_ones():
    doc = '<!DOCTYPE a [<!ATTLIST b kind CDATA "plain">]><a><b id="1">x</b></a>'
    assert edit(doc, "set", "/a/b/@id", "2") == doc.replace('id="1"', 'id="2"')


def test_verify_refuses_a_result_that_does_not_parse(monkeypatch):
    """The net under everything else: a bad splice is caught, not written."""
    monkeypatch.setattr(xmledit, "_splice", lambda raw, edits: raw[:-3])
    assert "internal error, nothing was changed" in error(POM, "set", "/project/version", "2")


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
