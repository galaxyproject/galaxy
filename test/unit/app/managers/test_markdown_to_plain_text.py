"""Test Markdown to plain text conversion, used for the text/plain part of emails."""

from galaxy.managers.markdown_util import to_plain_text


def test_links_keep_their_url():
    as_text = to_plain_text(
        "Your tool run has completed (1 ok).\n\n"
        "[View history](https://galaxy.example.org/histories/view?id=abc&b=1) or "
        "[the relative one](/histories/view?id=abc)."
    )
    assert as_text == (
        "Your tool run has completed (1 ok).\n\n"
        "View history (https://galaxy.example.org/histories/view?id=abc&b=1) or "
        "the relative one (/histories/view?id=abc)."
    )


def test_link_whose_text_is_its_url_is_not_repeated():
    assert to_plain_text("<https://galaxy.example.org> and <admin@example.org>") == (
        "https://galaxy.example.org and admin@example.org"
    )


def test_data_url_of_a_link_is_left_out():
    assert to_plain_text("[report](data:text/html;base64,AAAA) attached") == "report attached"


def test_emphasis_and_headers_are_dropped():
    assert to_plain_text("# Header\n\nSome **bold**, *em* and `code`.") == "Header\n\nSome bold, em and code."


def test_lists():
    as_text = to_plain_text("Intro\n\n- one\n- two\n    - nested\n\nSteps:\n\n1. first\n2. second\n\nOutro")
    assert as_text == "Intro\n\n- one\n- two\n  - nested\n\nSteps:\n\n1. first\n2. second\n\nOutro"


def test_ordered_list_counts_from_its_start():
    assert to_plain_text('<ol start="3"><li>three</li><li>four</li></ol>') == "3. three\n4. four"


def test_loose_list_items_stay_on_the_marker_line():
    assert to_plain_text("- one\n\n- two") == "- one\n- two"


def test_code_block_keeps_whitespace():
    assert to_plain_text("Code:\n\n    a  b\n      c\n") == "Code:\n\na  b\n  c"


def test_fenced_code_keeps_indentation():
    assert to_plain_text("```\nif x:\n    y\n```\n\nafter") == "if x:\n    y\n\nafter"


def test_tables():
    assert to_plain_text("| a | b |\n|---|---|\n| 1 | 2 |") == "a | b\n1 | 2"


def test_entities_are_decoded():
    assert to_plain_text("Fish &amp; chips < 3") == "Fish & chips < 3"


def test_literal_script_and_style_tags_keep_the_text_around_them():
    assert to_plain_text("Workflow **<style>** has completed.\n\n[View](https://galaxy.example.org/i)") == (
        "Workflow has completed.\n\nView (https://galaxy.example.org/i)"
    )
    assert to_plain_text("a <script>alert(1)</script> b") == "a alert(1) b"


def test_line_breaks_inside_a_paragraph_are_kept():
    assert to_plain_text("Dear users,\nmaintenance  on:\n- Monday\n- Tuesday") == (
        "Dear users,\nmaintenance on:\n- Monday\n- Tuesday"
    )
    assert to_plain_text("```\nline 1\nline 2\n```\n\nafter") == "line 1\nline 2\n\nafter"
