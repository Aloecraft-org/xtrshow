# ./tests/test_xmledit.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""xmledit: set, delete and append in XML bytes, touching nothing else."""
import random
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
        "port='80'/>", "port='80' host='a \"b\" &lt;c> &amp;'/>"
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


# --- markup that is easy to misread ---------------------------------------
#
# expat says where a tag starts and nothing else about its layout, so the
# end of the tag and the place of each attribute are found by a scanner in
# xmledit. These are the inputs that would fool a careless one.


@pytest.mark.parametrize(
    "doc, action, path, value, expected",
    [
        # > and /> inside an attribute value do not end the tag.
        ('<a><b x="1>2" y=\'3\'>t</b></a>', "set", "/a/b/@y", "4",
         '<a><b x="1>2" y=\'4\'>t</b></a>'),
        ('<a><b x="1>2">t</b></a>', "set", "/a/b", "u", '<a><b x="1>2">u</b></a>'),
        ('<a><b x="/>" y="1"/></a>', "set", "/a/b/@y", "2", '<a><b x="/>" y="2"/></a>'),
        ('<a><b x="/>"/></a>', "set", "/a/b", "u", '<a><b x="/>">u</b></a>'),
        # The other kind of quote inside a value does not end the value.
        ('<a><b x="it\'s" y=\'say "hi"\'>t</b></a>', "set", "/a/b/@y", "z",
         '<a><b x="it\'s" y=\'z\'>t</b></a>'),
        # Space around the = of an attribute.
        ('<a><b x = "1"  y= \'2\'>t</b></a>', "set", "/a/b/@x", "9",
         '<a><b x = "9"  y= \'2\'>t</b></a>'),
        # Space inside an end tag.
        ("<a><v>1</v ><w>2</w\n></a >", "set", "/a/v", "2", "<a><v>2</v ><w>2</w\n></a >"),
        ("<a>\n  <v>1</v >\n  <w>2</w\n>\n</a >", "del", "/a/w", None, "<a>\n  <v>1</v >\n</a >"),
        # A name that is the start of its sibling's name.
        ("<a><ver>0</ver><version>1</version></a>", "set", "/a/ver", "2",
         "<a><ver>2</ver><version>1</version></a>"),
        # An attribute and an element with the same name.
        ('<a v="1"><v>2</v></a>', "set", "/a/@v", "3", '<a v="3"><v>2</v></a>'),
        # A prefixed attribute.
        ('<p xmlns:xsi="u" xsi:loc="a"><v>1</v></p>', "set", "/p/@xsi:loc", "b",
         '<p xmlns:xsi="u" xsi:loc="b"><v>1</v></p>'),
        # Things that look like elements and are not.
        ("<a><!-- <v>0</v> --><v>1</v></a>", "set", "/a/v", "2",
         "<a><!-- <v>0</v> --><v>2</v></a>"),
        ("<a><n><![CDATA[</n><v>x</v>]]></n><v>1</v></a>", "set", "/a/v", "2",
         "<a><n><![CDATA[</n><v>x</v>]]></n><v>2</v></a>"),
        ('<?xml version="1.0"?>\n<!DOCTYPE a [<!ELEMENT a ANY>]>\n<?pi <v>?>\n<a><v>1</v></a>',
         "set", "/a/v", "2",
         '<?xml version="1.0"?>\n<!DOCTYPE a [<!ELEMENT a ANY>]>\n<?pi <v>?>\n<a><v>2</v></a>'),
        # Text that would end a CDATA section if it were left alone.
        ("<a><v>1</v></a>", "set", "/a/v", "x]]>y", "<a><v>x]]&gt;y</v></a>"),
        # A tab in an attribute value would be read back as a space.
        ('<a v="1"/>', "set", "/a/@v", '"a\tb"', '<a v="a&#9;b"/>'),
        # The root itself.
        ("<a>x</a>", "set", "/a", "y", "<a>y</a>"),
        ("<a/>", "set", "/a", "y", "<a>y</a>"),
        ("<a/>", "set", "/a/@v", '""', '<a v=""/>'),
    ],
)
def test_markup_that_is_easy_to_misread(doc, action, path, value, expected):
    assert edit(doc, action, path, value) == expected


def test_offsets_are_bytes_not_characters():
    """Multi-byte text before the edit must not shift where the edit lands."""
    doc = '<a t="日本語"><n>日本語 😀 é</n><v k="é😀" j="1">1</v></a>'
    assert edit(doc, "set", "/a/v", "2") == doc.replace(">1<", ">2<")
    assert edit(doc, "set", "/a/v/@j", "2") == doc.replace('j="1"', 'j="2"')
    assert edit(doc, "del", "/a/v/@k") == doc.replace(' k="é😀"', "")
    assert edit(doc, "append", "/a", "<w>ü</w>") == doc.replace("</a>", "<w>ü</w></a>")


def test_text_equal_once_entities_are_read_is_a_no_op():
    assert edit("<a><v>a &amp; b &#x41;</v></a>", "set", "/a/v", "a & b A") is None


def test_set_in_windows_1252():
    doc = '<?xml version="1.0" encoding="windows-1252"?><a><v>1</v></a>'
    out = xmledit.edit(doc.encode("cp1252"), "set", "/a/v", "€ é ✓")
    # The euro sign exists in this encoding; the check mark does not.
    assert out == doc.replace("1</v>", "€ é &#10003;</v>").encode("cp1252")


# --- layout of what gets added, continued ----------------------------------


def test_append_under_a_comment_in_an_otherwise_empty_block():
    doc = "<a>\n  <deps>\n    <!-- none yet -->\n  </deps>\n</a>\n"
    assert edit(doc, "append", "/a/deps", "<dep><id>x</id></dep>") == (
        "<a>\n  <deps>\n    <!-- none yet -->\n    <dep>\n      <id>x</id>\n    </dep>\n"
        "  </deps>\n</a>\n"
    )
    inline = "<a>\n  <deps><!-- none yet --></deps>\n</a>\n"
    assert edit(inline, "append", "/a/deps", "<dep/>") == inline.replace(
        "--></deps>", "--><dep/></deps>"
    )


def test_a_new_attribute_is_written_like_the_last_one():
    one_per_line = "<a>\n  <b\n      x=\"1\"\n      y='2'\n  />\n</a>\n"
    assert edit(one_per_line, "set", "/a/b/@z", "it's") == one_per_line.replace(
        "y='2'\n", "y='2'\n      z='it&apos;s'\n"
    )
    aligned = '<a>\r\n  <b x="1"\r\n     y="2">t</b>\r\n</a>\r\n'
    assert edit(aligned, "set", "/a/b/@z", "9") == aligned.replace(
        'y="2">', 'y="2"\r\n     z="9">'
    )


def test_del_of_the_only_child_leaves_the_parents_tags_where_they_were():
    doc = "<a>\n  <b>\n    <c/>\n  </b>\n</a>\n"
    assert edit(doc, "del", "/a/b/c") == "<a>\n  <b>\n  </b>\n</a>\n"


def test_append_goes_before_trailing_text():
    doc = "<a>\n  <b/>\n  tail\n</a>\n"
    assert edit(doc, "append", "/a", "<c/>") == "<a>\n  <b/>\n  <c/>\n  tail\n</a>\n"


# --- children set apart by blank lines -------------------------------------

# A .csproj: every section between blank lines, the end tag included.
SPACED = "<p>\n\n  <a>1</a>\n\n  <b>2</b>\n\n</p>\n"
# A pom.xml: a blank line between sections and none before the end tag.
STACKED = "<p>\n  <a>1</a>\n\n  <b>2</b>\n</p>\n"
# The .csproj a template starts as: one section, CRLF.
ALONE = "<p>\r\n\r\n  <a>1</a>\r\n\r\n</p>\r\n"


def test_append_puts_a_blank_line_before_a_new_section():
    assert edit(SPACED, "append", "/p", "<c>3</c>") == SPACED.replace(
        "  <b>2</b>\n", "  <b>2</b>\n\n  <c>3</c>\n"
    )
    assert edit(STACKED, "append", "/p", "<c>3</c>") == STACKED.replace(
        "  <b>2</b>\n", "  <b>2</b>\n\n  <c>3</c>\n"
    )


def test_append_after_an_only_child_goes_by_the_gap_above_it():
    assert edit(ALONE, "append", "/p", "<b><c/></b>") == ALONE.replace(
        "  <a>1</a>\r\n", "  <a>1</a>\r\n\r\n  <b>\r\n    <c/>\r\n  </b>\r\n"
    )


def test_append_adds_no_blank_line_between_children_that_have_none():
    """The last two children decide, not the first: these two are together."""
    doc = "<p>\n\n  <a>1</a>\n\n  <b>2</b>\n  <c>3</c>\n</p>\n"
    assert edit(doc, "append", "/p", "<d/>") == doc.replace("</c>\n", "</c>\n  <d/>\n")


def test_a_comment_above_the_last_child_does_not_hide_the_blank_line():
    doc = "<p>\n  <a/>\n\n  <!-- about b -->\n  <b/>\n</p>\n"
    assert edit(doc, "append", "/p", "<c/>") == doc.replace("<b/>\n", "<b/>\n\n  <c/>\n")


def test_several_elements_appended_together_stay_together():
    assert edit(STACKED, "append", "/p", "<c/><d/>") == STACKED.replace(
        "  <b>2</b>\n", "  <b>2</b>\n\n  <c/>\n  <d/>\n"
    )


def test_set_creates_a_section_with_its_blank_line():
    assert edit(STACKED, "set", "/p/c", "3") == STACKED.replace(
        "  <b>2</b>\n", "  <b>2</b>\n\n  <c>3</c>\n"
    )


@pytest.mark.parametrize(
    "doc, path, expected",
    [
        # Between two blank lines: one of them goes.
        (SPACED, "/p/a", "<p>\n\n  <b>2</b>\n\n</p>\n"),
        (SPACED, "/p/b", "<p>\n\n  <a>1</a>\n\n</p>\n"),
        (ALONE, "/p/a", "<p>\r\n\r\n</p>\r\n"),
        # A blank line that only set it apart from the one neighbour it had.
        (STACKED, "/p/b", "<p>\n  <a>1</a>\n</p>\n"),
        (STACKED, "/p/a", "<p>\n  <b>2</b>\n</p>\n"),
        # A blank line that still separates what is left stays.
        ("<p>\n  <a/>\n\n  <b/>\n  <c/>\n</p>\n", "/p/b", "<p>\n  <a/>\n\n  <c/>\n</p>\n"),
        ("<p>\n  <a/>\n  <b/>\n\n  <c/>\n</p>\n", "/p/b", "<p>\n  <a/>\n\n  <c/>\n</p>\n"),
        # And where there are none, nothing but the element goes.
        ("<p>\n  <a/>\n  <b/>\n</p>\n", "/p/a", "<p>\n  <b/>\n</p>\n"),
    ],
)
def test_del_takes_a_blank_line_that_would_be_left_over(doc, path, expected):
    assert edit(doc, "del", path) == expected


def test_del_inside_the_root_leaves_the_blank_lines_of_the_prolog():
    doc = '<?xml version="1.0"?>\n\n<p>\n\n  <a/>\n\n</p>\n'
    assert edit(doc, "del", "/p/a") == '<?xml version="1.0"?>\n\n<p>\n\n</p>\n'


@pytest.mark.parametrize("doc", [SPACED, STACKED, ALONE], ids=["spaced", "stacked", "alone"])
def test_append_then_del_is_the_file_you_started_with(doc):
    added = edit(doc, "append", "/p", "<new><x>1</x></new>")
    assert added != doc
    assert edit(added, "del", "/p/new") == doc


# --- every edit, checked against a model ----------------------------------


class _Model:
    """What a document should contain, kept beside the text being edited."""

    def __init__(self, name):
        self.name = name
        self.attrs = {}
        self.text = ""
        self.kids = []


_NAMES = ["a", "b", "c", "item", "x-y", "n.s", "_q"]
_TEXTS = ["", "1", "two words", "a & b", "<lt>", "é😀", 'it\'s "q"', "x]]>y", "  pad  "]


def _escaped(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _random_tree(rng, depth=0):
    node = _Model(rng.choice(_NAMES))
    for key in rng.sample(["id", "k", "r_s", "x"], rng.randint(0, 2)):
        node.attrs[key] = rng.choice(_TEXTS)
    if depth < 3 and rng.random() < 0.6:
        node.kids = [_random_tree(rng, depth + 1) for _ in range(rng.randint(1, 4))]
    else:
        node.text = rng.choice(_TEXTS)
    return node


def _write_tree(rng, node, style, indent=""):
    """Serialize a model in one of several layouts, with varied tag spelling."""
    quote = '"' if style == "inline" else rng.choice(["\"", "'"])
    gap = " " if style == "inline" else rng.choice([" ", "  ", "\n" + indent + "    "])
    attrs = ""
    for key, value in node.attrs.items():
        value = _escaped(value).replace(quote, "&quot;" if quote == '"' else "&apos;")
        attrs += f"{gap}{key}={quote}{value}{quote}"
    if not node.kids:
        if node.text == "" and rng.random() < 0.5:
            return f"<{node.name}{attrs}{rng.choice(['', ' '])}/>"
        return f"<{node.name}{attrs}>{_escaped(node.text)}</{node.name}>"
    if style == "inline":
        body = "".join(_write_tree(rng, kid, style) for kid in node.kids)
        return f"<{node.name}{attrs}>{body}</{node.name}>"
    inner = indent + style
    body = ""
    for kid in node.kids:
        body += "\n" + inner + _write_tree(rng, kid, style, inner)
        body += " <!-- note -->" if rng.random() < 0.1 else ""
    return f"<{node.name}{attrs}>{body}\n{indent}</{node.name}>"


def _shape(node):
    text = node.text if not node.kids else ""
    return (node.name, sorted(node.attrs.items()), text, [_shape(k) for k in node.kids])


def _shape_read(element):
    kids = list(element)
    text = (element.text or "") if not kids else ""
    # A parent emptied by DEL keeps the line breaks its children sat between.
    text = text if text.strip() else ""
    return (element.tag, sorted(element.attrib.items()), text, [_shape_read(k) for k in kids])


def _numbered(node, path, out):
    """Every node with a path that names exactly it, by position."""
    out.append((node, path))
    seen = {}
    for kid in node.kids:
        seen[kid.name] = seen.get(kid.name, 0) + 1
        _numbered(kid, f"{path}/{kid.name}[{seen[kid.name]}]", out)
    return out


def _random_xml_step(rng, root):
    """Change the model at random; return the directive that asks for the same."""
    nodes = _numbered(root, "/" + root.name, [])
    node, path = rng.choice(nodes)
    leafy = not node.kids and not node.text.strip()
    action = rng.choice(["text", "attr", "del-attr", "del", "append", "create"])
    if action == "text" and not node.kids:
        node.text = rng.choice(_TEXTS)
        return "set", path, f'"{node.text}"'
    if action == "attr":
        key = rng.choice(["id", "k", "new", "r_s"])
        node.attrs[key] = rng.choice(_TEXTS)
        return "set", f"{path}/@{key}", f'"{node.attrs[key]}"'
    if action == "del-attr" and node.attrs:
        key = rng.choice(sorted(node.attrs))
        del node.attrs[key]
        return "del", f"{path}/@{key}", None
    if action == "del" and node is not root:
        parent = next(n for n, _path in nodes if node in n.kids)
        parent.kids.remove(node)
        return "del", path, None
    if action == "append" and (node.kids or leafy):
        added = _Model("added")
        added.attrs["u"] = str(rng.randint(0, 10**9))
        inner = ""
        if rng.random() < 0.5:
            child = _Model("g")
            child.text = "t"
            added.kids, inner = [child], "<g>t</g>"
        node.text = ""
        node.kids.append(added)
        return "append", path, f'<added u="{added.attrs["u"]}">{inner}</added>'
    if action == "create" and (node.kids or leafy) and all(k.name != "made" for k in node.kids):
        made, deep = _Model("made"), _Model("deep")
        deep.text, made.kids = "v", [deep]
        node.text = ""
        node.kids.append(made)
        return "set", f"{path}/made/deep", "v"
    return None


def test_random_edit_sequences_match_a_model():
    """
    Runs of edits on documents in several layouts, with multi-line tags,
    both quote styles, CRLF and a byte order mark in the mix. After every
    edit the result is read with ElementTree, which shares no code with
    xmledit, and compared with the same changes made to a plain model.
    """
    rng = random.Random(20261128)
    steps = 0
    while steps < 3000:
        root = _random_tree(rng)
        style = rng.choice(["inline", "  ", "    ", "\t"])
        head = rng.choice(
            ["", '<?xml version="1.0" encoding="UTF-8"?>\n', '﻿<?xml version="1.0"?>\n<!-- top -->\n']
        )
        doc = head + _write_tree(rng, root, style) + rng.choice(["", "\n"])
        if rng.random() < 0.3:
            doc = doc.replace("\n", "\r\n")
        raw = doc.encode("utf-8")
        for _ in range(6):
            directive = _random_xml_step(rng, root)
            if directive is None:
                continue
            out = xmledit.edit(raw, *directive)
            raw = raw if out is None else out
            read = ET.fromstring(raw.decode("utf-8-sig").encode("utf-8"))
            assert _shape_read(read) == _shape(root), (directive, raw)
            steps += 1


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
