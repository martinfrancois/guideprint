import pytest

from guideprint.markdown import isolate_image_lines, parse_note, repair_strong
from guideprint.model import (
    Code,
    CodeBlock,
    Emph,
    Image,
    Link,
    ListBlock,
    Paragraph,
    Strong,
    Text,
    plain_text,
)


def test_title_comes_from_front_matter() -> None:
    doc = parse_note('---\ntitle: "My guide"\n---\n\n# Something else\n', "file")
    assert doc.title == "My guide"
    assert doc.meta["title"] == "My guide"


def test_title_falls_back_to_first_heading_then_file_name() -> None:
    assert parse_note("# Heading\n\ntext\n", "file").title == "Heading"
    assert parse_note("just text\n", "file").title == "file"


def test_image_only_paragraph_becomes_image_block() -> None:
    doc = parse_note("![alt](<./attachments/a b.png>)\n", "f")
    assert doc.blocks == [Image(path="./attachments/a b.png", alt="alt")]


def test_multiple_images_in_one_paragraph_become_separate_blocks() -> None:
    doc = parse_note("![Before](a.png) ![After](b.png)\n", "f")
    assert doc.blocks == [Image("a.png", "Before"), Image("b.png", "After")]


def test_image_inside_link_becomes_alt_text() -> None:
    doc = parse_note("[![Preview](small.png)](full.png)\n", "f")
    assert doc.blocks == [Paragraph([Link("full.png", [Text("Preview")])])]


def test_image_inside_emphasis_becomes_alt_text() -> None:
    doc = parse_note("*![Preview](small.png)*\n", "f")
    assert doc.blocks == [Paragraph([Emph([Text("Preview")])])]


@pytest.mark.parametrize(
    "code",
    ["```python\nif ready:\n    run()\n```\n", "    if ready:\n        run()\n"],
    ids=["fenced", "indented"],
)
def test_code_block_preserves_relative_indentation(code: str) -> None:
    doc = parse_note("Example\n\n" + code, "f")
    assert doc.blocks == [Paragraph([Text("Example")]), CodeBlock("if ready:\n    run()")]


def test_inline_code_keeps_literal_asterisks() -> None:
    doc = parse_note("Type `*name*`\n", "f")
    assert doc.blocks == [Paragraph([Text("Type "), Code("*name*")])]


def test_blockquote_is_unwrapped_into_its_inner_blocks() -> None:
    doc = parse_note("> First\n>\n> Second\n", "f")
    assert doc.blocks == [Paragraph([Text("First")]), Paragraph([Text("Second")])]


def test_horizontal_rule_is_skipped() -> None:
    doc = parse_note("Before\n\n---\n\nAfter\n", "f")
    assert doc.blocks == [Paragraph([Text("Before")]), Paragraph([Text("After")])]


def test_bold_with_trailing_space_is_repaired() -> None:
    doc = parse_note("Do this **before **the program starts\n", "f")
    paragraph = doc.blocks[0]
    assert isinstance(paragraph, Paragraph)
    assert Strong([Text("before")]) in paragraph.children
    assert plain_text(paragraph.children) == "Do this before the program starts"


def test_empty_bold_and_glued_bold_are_repaired() -> None:
    assert plain_text(repair_strong("with** **x")) == "with x"
    assert repair_strong("20210821**_2**.csv") == [
        Text("20210821"),
        Strong([Text("_2")]),
        Text(".csv"),
    ]


def test_bold_repair_leaves_plain_text_alone() -> None:
    assert repair_strong("a * b ** c") == [Text("a * b ** c")]


@pytest.mark.parametrize(
    ("path", "suffix"),
    [
        ("./a.png", ""),
        ("./attachments/Screenshot (1).png", ""),
        ("./attachments/Screenshot (1).png", ' "Preview"'),
        ("./attachments/Screenshot (1).png", '  "Preview (detail)"  '),
        ("./attachments/Screenshot (1).png", "   "),
    ],
)
def test_list_marker_directly_under_image_starts_a_list(path: str, suffix: str) -> None:
    markdown = f"1. Step\n\n    ![shot](<{path}>{suffix})\n    2. Next\n\n    3. Last\n"
    doc = parse_note(markdown, "f")
    outer = doc.blocks[0]
    assert isinstance(outer, ListBlock)
    blocks = outer.items[0].blocks
    assert blocks[1] == Image(path=path, alt="shot")
    inner = blocks[2]
    assert isinstance(inner, ListBlock)
    assert inner.start == 2
    assert [plain_text(i.blocks[0].children) for i in inner.items] == ["Next", "Last"]  # type: ignore[union-attr]


def test_isolate_image_lines_skips_fenced_code() -> None:
    fenced = "```\n![x](a.png)\nnext\n```\n"
    assert isolate_image_lines(fenced) == fenced


@pytest.mark.parametrize(
    ("opening", "example", "closing"),
    [("~~~", "```", "~~~"), ("````md", "```", "`````"), ("~~~md", "~~~ text", "~~~  ")],
)
def test_only_a_matching_fence_ends_code(opening: str, example: str, closing: str) -> None:
    fenced = f"{opening}\n{example}\n![example](a.png)\nkeep\n{closing}\n"
    source = fenced + "![shot](b.png)\n2. Next\n"
    assert isolate_image_lines(source) == fenced + "![shot](b.png)\n\n2. Next\n"


def test_angle_bracket_placeholder_is_kept_as_text() -> None:
    doc = parse_note('setx PASSWORD "<password>"\n', "f")
    paragraph = doc.blocks[0]
    assert isinstance(paragraph, Paragraph)
    assert plain_text(paragraph.children) == 'setx PASSWORD "<password>"'


def test_table_rows_become_paragraphs() -> None:
    doc = parse_note("| a | b |\n|---|---|\n| 1 | 2 |\n", "f")
    # CommonMark preset has no tables, so the rows print as written.
    assert all(isinstance(block, Paragraph) for block in doc.blocks)
