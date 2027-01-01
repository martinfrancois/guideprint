import subprocess
import sys
from functools import partial
from itertools import pairwise
from pathlib import Path

import pikepdf
import pymupdf
import pytest
import typst
from PIL import ExifTags, Image

from guideprint.cli import main, slugify
from guideprint.export import Note, load_export
from guideprint.markdown import parse_note
from guideprint.model import Heading, plain_text
from guideprint.normalize import normalize
from guideprint.render import RenderOptions, render_note
from tests.conftest import synthetic_barcode, synthetic_screenshot, write_note

BARCODE_MM = 33.5
PT_PER_MM = 72 / 25.4


def _title_and_parts(note: Note) -> tuple[str, list[str]]:
    """The note's title and the level-1 headings after the first, which are
    the parts that start a new page. Read from the note, so the tests do not
    care what language the example is written in."""
    doc = normalize(parse_note(note.path.read_text(encoding="utf-8"), note.path.stem))
    level_one = [b for b in doc.blocks if isinstance(b, Heading) and b.level == 1]
    headings = [plain_text(b.children) for b in level_one]
    return doc.title, headings[1:]


def _images_by_page(pdf: Path) -> list[list[tuple[int, int, float, float]]]:
    """Per page: (pixel width, pixel height, placed width mm, placed height mm)."""
    out = []
    with pymupdf.open(pdf) as doc:
        for page in doc:
            placed = []
            for entry in page.get_images(full=True):
                for rect in page.get_image_rects(entry[0]):
                    placed.append(
                        (entry[2], entry[3], rect.width / PT_PER_MM, rect.height / PT_PER_MM)
                    )
            out.append(placed)
    return out


def _page_texts(pdf: Path) -> list[str]:
    with pymupdf.open(pdf) as doc:
        return [page.get_text() for page in doc]


def test_example_builds_with_barcodes_at_scanner_size(example_dir: Path, tmp_path: Path) -> None:
    note = load_export(example_dir, tmp_path)[0]
    pdf = render_note(note, tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "build")
    pages = _images_by_page(pdf)
    barcodes = [img for page in pages for img in page if abs(img[2] - BARCODE_MM) < 0.1]
    assert len(barcodes) == 12
    assert all(2 < px_w / px_h < 4 for px_w, px_h, _, _ in barcodes)
    texts = _page_texts(pdf)
    title, parts = _title_and_parts(note)
    assert title in texts[0]
    for part in parts:
        assert any(text.lstrip().startswith(part) for text in texts), "new page per part"


def test_example_screenshots_print_at_natural_size(example_dir: Path, tmp_path: Path) -> None:
    note = load_export(example_dir, tmp_path)[0]
    pdf = render_note(note, tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "build")
    placed = {img[0:2]: img[2] for page in _images_by_page(pdf) for img in page}
    # screenshot-05.jpg is 332x212 px without density, so 96 px per inch.
    assert placed[(332, 212)] == pytest.approx(332 / 96 * 25.4, abs=0.1)
    # screenshot-03@2x.png is 902 px wide at twice the logical resolution, but
    # taller than the page allows, so the height cap decides its width.
    natural_mm = 902 / 192 * 25.4
    capped_mm = RenderOptions().max_image_height_mm * 902 / 1388
    assert capped_mm < natural_mm
    assert placed[(902, 1388)] == pytest.approx(capped_mm, abs=0.1)


@pytest.mark.parametrize(
    ("width", "height", "expected_width_mm"),
    [
        (200, 100, 200 / 96 * 25.4),  # Natural size.
        (1200, 200, 210 - 2 * RenderOptions().margin_mm),  # Column width.
        (200, 1200, RenderOptions().max_image_height_mm / 6),  # Height cap.
    ],
)
def test_svg_respects_column_and_height_limits(
    tmp_path: Path, width: int, height: int, expected_width_mm: float
) -> None:
    note = write_note(tmp_path, "# Guide\n\n![diagram](<./attachments/diagram.svg>)\n", {})
    (tmp_path / "attachments" / "diagram.svg").write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
        f'<rect width="{width}" height="{height}"/></svg>',
        encoding="utf-8",
    )
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    with pymupdf.open(pdf) as doc:
        # The SVG rectangle is a vector drawing, not a raster image.
        [drawing] = doc[0].get_drawings()
        rect = drawing["rect"]
        assert rect.width / PT_PER_MM == pytest.approx(expected_width_mm, abs=0.1)
        assert rect.height / PT_PER_MM == pytest.approx(expected_width_mm * height / width, abs=0.1)


def test_caption_and_picture_share_a_page(tmp_path: Path) -> None:
    filler = "\n\n".join(
        f"{n}. Filler step number {n} with enough words to fill a line." for n in range(1, 40)
    )
    markdown = (
        f"# Guide\n\n{filler}\n\n"
        "40. Look at this dialog:\n\n    - \n\n    ![shot](<./attachments/shot.png>)\n\n"
        "41. Then scan:\n\n    - \n\n    ![code](<./attachments/code.png>)\n"
    )
    note = write_note(
        tmp_path / "note",
        markdown,
        {"shot.png": synthetic_screenshot(400, 900), "code.png": synthetic_barcode()},
    )
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    texts = _page_texts(pdf)
    pages = _images_by_page(pdf)
    assert len(texts) >= 2
    for caption, size in (("Look at this dialog:", (400, 900)), ("Then scan:", (600, 200))):
        page_of_caption = next(i for i, text in enumerate(texts) if caption in text)
        assert any(img[0:2] == size for img in pages[page_of_caption]), caption


def test_barcodes_line_up_in_one_column_with_room_between_them(tmp_path: Path) -> None:
    filler = "\n\n".join(f"Paragraph {n} of filler text." for n in range(1, 21))
    steps = "\n\n".join(
        f"- Barcode {n}\n\n- \n\n![b{n}](<./attachments/b{n}.png>)" for n in range(1, 5)
    )
    markdown = (
        f"# Guide\n\n{filler}\n\n1. Scan these:\n\n"
        + "\n".join("    " + line for line in steps.splitlines())
        + "\n\n2. And these:\n\n"
        + "\n".join("    " + line for line in steps.splitlines())
        + "\n"
    )
    images = {f"b{n}.png": synthetic_barcode(seed=n) for n in range(1, 5)}
    note = write_note(tmp_path / "note", markdown, images)
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    pages = _images_by_page(pdf)
    texts = _page_texts(pdf)
    with pymupdf.open(pdf) as doc:
        rects = [
            (i, r)
            for i, page in enumerate(doc)
            for entry in page.get_images(full=True)
            for r in page.get_image_rects(entry[0])
        ]
    assert len(rects) == 8
    assert len({i for i, _ in rects}) == 1, "both barcode steps on one page"
    page_index = rects[0][0]
    assert "Scan these:" in texts[page_index] and "And these:" in texts[page_index]
    # Paragraph 20 introduces the list, so it moves along with the group.
    assert "Paragraph 19" not in texts[page_index], "the group moved to a fresh page as a whole"
    assert len({round(r.x0, 1) for _, r in rects}) == 1, "one column"
    ordered = sorted((r for _, r in rects), key=lambda r: r.y0)
    for above, below in pairwise(ordered):
        assert (below.y0 - above.y1) / PT_PER_MM >= 5
    assert pages[page_index][0][2] == pytest.approx(BARCODE_MM, abs=0.1)


def test_intro_line_is_not_stranded_before_a_page_break(tmp_path: Path) -> None:
    filler = "\n\n".join(
        f"Paragraph {n} of filler text that takes up one line." for n in range(1, 41)
    )
    steps = "\n\n".join(
        f"- Barcode {n}\n\n- \n\n![b{n}](<./attachments/b{n}.png>)" for n in range(1, 4)
    )
    markdown = f"# Guide\n\n{filler}\n\nScan all of these barcodes now:\n\n{steps}\n"
    images = {f"b{n}.png": synthetic_barcode(seed=n) for n in range(1, 4)}
    note = write_note(tmp_path / "note", markdown, images)
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    texts = _page_texts(pdf)
    intro_page = next(i for i, text in enumerate(texts) if "Scan all of these" in text)
    assert "Barcode 1" in texts[intro_page]


def test_short_section_moves_to_a_fresh_page_as_a_whole(tmp_path: Path) -> None:
    filler = "\n\n".join(f"Paragraph {n} of filler text." for n in range(1, 30))
    markdown = (
        f"# Guide\n\n## Long part\n\n{filler}\n\n"
        "## Short part\n\n1. Plug in\n\n2. Look:\n\n"
        "    - \n\n    ![shot](<./attachments/shot.png>)\n\n3. Done\n"
    )
    note = write_note(tmp_path / "note", markdown, {"shot.png": synthetic_screenshot(400, 700)})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    texts = _page_texts(pdf)
    assert len(texts) == 2
    assert "Paragraph 29" in texts[0] and "Short part" not in texts[0]
    assert all(part in texts[1] for part in ("Short part", "Plug in", "Look:", "Done"))


def test_section_longer_than_a_page_still_flows(tmp_path: Path) -> None:
    filler = "\n\n".join(f"Paragraph {n} of filler text." for n in range(1, 120))
    note = write_note(tmp_path / "note", f"# Guide\n\n## Long part\n\n{filler}\n", {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    texts = _page_texts(pdf)
    assert len(texts) >= 3
    assert "Paragraph 1 " in texts[0]


def test_hand_broken_lines_copy_out_one_per_line(tmp_path: Path) -> None:
    long = 'setx URL "jdbc:postgresql://' + "x" * 70 + '.example.com:5432/db"'
    first, last = '# Guide\n\n1. Run:\n\n    - setx A "1"  \n', '        setx B "2"\n'
    markdown = first + f"        {long}  \n" + last
    note = write_note(tmp_path / "note", markdown, {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    lines = [line for line in _page_texts(pdf)[0].splitlines() if "setx" in line]
    # The bullet belongs to the list item the note put the commands in.
    assert lines == ['• setx A "1"', long, 'setx B "2"']


def test_zero_width_hand_broken_line_still_builds(tmp_path: Path) -> None:
    """An empty link measures 0pt wide; scaling that line to the column must not
    divide by zero."""
    markdown = "# Guide\n\n[](https://example.com)  \nsecond line\n"
    note = write_note(tmp_path / "note", markdown, {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    assert "second line" in _page_texts(pdf)[0]


def test_hand_broken_lines_are_separate_paragraphs_in_the_tag_tree(tmp_path: Path) -> None:
    """Adobe Reader copies by structure tags: lines inside one paragraph tag
    come out as one line, so each hand-broken line needs a tag of its own."""
    markdown = "# Guide\n\n1. Run:\n\n    - setx A 1  \n        setx B 2  \n        setx C 3\n"
    note = write_note(tmp_path / "note", markdown, {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    with pikepdf.open(pdf) as doc:
        root = doc.Root.StructTreeRoot
        assert isinstance(root, pikepdf.Dictionary)
        bodies = [n for n in _struct_nodes(root) if str(n.get("/S")) == "/LBody"]
    paragraphs_per_body = [
        sum(1 for kid in _kids(body) if str(kid.get("/S")) == "/P") for body in bodies
    ]
    assert 3 in paragraphs_per_body


def _kids(node: pikepdf.Dictionary) -> list[pikepdf.Dictionary]:
    kids = node.get("/K")
    if isinstance(kids, pikepdf.Dictionary):
        return [kids]
    if isinstance(kids, pikepdf.Array):
        return [kid for kid in kids if isinstance(kid, pikepdf.Dictionary)]
    return []


def _struct_nodes(node: pikepdf.Dictionary) -> list[pikepdf.Dictionary]:
    out = [node]
    for kid in _kids(node):
        out.extend(_struct_nodes(kid))
    return out


def test_lang_option_sets_the_language_of_the_text(tmp_path: Path) -> None:
    """The language must reach the body text, not only the document catalog:
    Typst tags any text whose language differs from the document's with its own
    /Lang, so text left at the default "en" shows up there when --lang is "de"."""
    note = write_note(tmp_path / "note", "# Guide\n\nHello world.\n", {})
    pdf = render_note(
        Note(note), tmp_path / "out.pdf", RenderOptions(lang="de"), build_dir=tmp_path / "b"
    )
    with pikepdf.open(pdf) as doc:
        assert str(doc.Root.get("/Lang")) == "de"
        root = doc.Root.StructTreeRoot
        assert isinstance(root, pikepdf.Dictionary)
        tagged = {str(n["/Lang"]) for n in _struct_nodes(root) if "/Lang" in n}
    assert tagged <= {"de"}


def test_path_moves_to_the_next_line_whole_but_an_overlong_one_still_wraps(tmp_path: Path) -> None:
    path = "C:\\Dropbox\\Club 2021\\Data\\20210821.csv"
    overlong = "C:\\" + "\\".join(f"Folder {n:02d}" for n in range(30)) + "\\file.csv"
    markdown = (
        "# Guide\n\n"
        + "\n\n".join(f'{prefix} the path: "{path}" and on' for prefix in _PREFIXES)
        + f'\n\nLong path: "{overlong}" end\n'
    )
    note = write_note(tmp_path / "note", markdown, {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    with pymupdf.open(pdf) as doc:
        page = doc[0]
        lines = [
            "".join(span["text"] for span in line["spans"])
            for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", [])
        ]
        right_edge = page.rect.width - 14 / 25.4 * 72
        assert all(block[2] <= right_edge + 0.5 for block in page.get_text("blocks"))
    assert sum(1 for line in lines if f'"{path}"' in line) == len(_PREFIXES)
    assert not any(overlong in line for line in lines), "an overlong path wraps"
    assert any("Folder 00" in line for line in lines)


# Prefixes of different lengths push the path to different positions in the
# line, so at least one of them would have split it without the rule.
_PREFIXES = [("Text " * n).strip() for n in range(1, 12)]


def test_non_ascii_text_survives_to_the_pdf(tmp_path: Path) -> None:
    # German umlauts and a few other non-ASCII characters, as a guide in
    # another language would contain them.
    sample = "Grüße aus Zürich: Ärger, Öl, Übung, ß, 5 €, naïve, señor"
    note = write_note(tmp_path / "note", f"# Guide\n\n{sample}\n", {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    assert sample in _page_texts(pdf)[0]


def test_bundled_inter_italics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # An installed copy of Inter must not mask a missing face in the package.
    monkeypatch.setattr(typst, "compile", partial(typst.compile, ignore_system_fonts=True))
    note = write_note(tmp_path / "note", "# Guide\n\n*Italic*\n\n***Bold italic***\n", {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    with pymupdf.open(pdf) as doc:
        spans = {
            span["text"]: span
            for block in doc[0].get_text("dict")["blocks"]
            for line in block["lines"]
            for span in line["spans"]
        }
    assert spans["Italic"]["font"] == "Inter-Italic"
    assert spans["Bold italic"]["font"] == "Inter-BoldItalic"
    for text in ("Italic", "Bold italic"):
        assert spans[text]["flags"] & pymupdf.TEXT_FONT_ITALIC


def test_missing_attachment_still_builds(tmp_path: Path) -> None:
    note = write_note(tmp_path / "note", "# G\n\n![gone](<./attachments/gone.png>)\n", {})
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    assert "missing image: gone.png" in _page_texts(pdf)[0]


def test_same_basename_has_stable_attachment_paths(tmp_path: Path) -> None:
    markdown = "# Guide\n\n![first](<./a/img.png>)\n\n![second](<./b/img.png>)\n"
    note = write_note(tmp_path / "note", markdown, {})
    for folder, width in (("a", 320), ("b", 400)):
        directory = note.parent / folder
        directory.mkdir()
        synthetic_screenshot(width).save(directory / "img.png")

    build = tmp_path / "build"
    sources = []
    for _ in range(2):
        render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=build)
        sources.append((build / "main.typ").read_text(encoding="utf-8"))
    assert sources[0] == sources[1]
    assert "attachments/img.png" in sources[0]
    assert "attachments/img-2.png" in sources[0]


def test_converting_bmp_preserves_same_stem_png_in_pdf(tmp_path: Path) -> None:
    markdown = (
        "# Guide\n\n![first](<./attachments/photo.png>)\n\n![second](<./attachments/photo.bmp>)\n"
    )
    images = {"photo.png": synthetic_screenshot(320), "photo.bmp": synthetic_screenshot(400)}
    note = write_note(tmp_path / "note", markdown, images)
    pdf = render_note(Note(note), tmp_path / "out.pdf", RenderOptions(), build_dir=tmp_path / "b")
    assert sorted(img[:2] for page in _images_by_page(pdf) for img in page) == [
        (320, 300),
        (400, 300),
    ]


def test_exif_rotated_photo_respects_height_cap(tmp_path: Path) -> None:
    note = write_note(tmp_path, "# Guide\n\n![photo](<./attachments/phone.jpg>)\n", {})
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    synthetic_screenshot(1200, 600).save(tmp_path / "attachments" / "phone.jpg", exif=exif)
    options = RenderOptions()
    pdf = render_note(Note(note), tmp_path / "out.pdf", options, build_dir=tmp_path / "b")
    [(_, _, width, height)] = [img for page in _images_by_page(pdf) for img in page]
    assert height == pytest.approx(options.max_image_height_mm, abs=0.1)
    assert width == pytest.approx(options.max_image_height_mm / 2, abs=0.1)


def test_digital_variant_has_one_page_per_part(example_dir: Path, tmp_path: Path) -> None:
    note = load_export(example_dir, tmp_path)[0]
    options = RenderOptions(digital=True)
    pdf = render_note(note, tmp_path / "d.pdf", options, build_dir=tmp_path / "build")
    with pymupdf.open(pdf) as doc:
        heights = [page.rect.height for page in doc]
        firsts = [page.get_text().strip().splitlines()[0] for page in doc]
        widths = {round(page.rect.width) for page in doc}
    title, parts = _title_and_parts(note)
    assert firsts == [title, *parts]
    assert all(height > 842 for height in heights), "taller than A4"
    assert widths == {595}, "still as wide as A4"


def test_cli_writes_both_variants_by_default(example_zip: Path, tmp_path: Path) -> None:
    out = tmp_path / "guide.pdf"
    assert main([str(example_zip), "-o", str(out)]) == 0
    written = sorted(p.name for p in tmp_path.glob("*.pdf"))
    assert written == ["guide-digital.pdf", "guide-print.pdf"]


def test_cli_builds_from_zip(
    example_zip: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "guide.pdf"
    assert main([str(example_zip), "-o", str(out), "--variant", "print"]) == 0
    written = tmp_path / "guide-print.pdf"
    assert written.exists()
    assert capsys.readouterr().out.strip() == str(written)


def test_cli_writes_one_pdf_per_note_into_a_directory(tmp_path: Path) -> None:
    export = tmp_path / "export"
    write_note(export / "a", "---\ntitle: First note\n---\n\ntext\n", {})
    write_note(export / "b", "---\ntitle: Second / note\n---\n\ntext\n", {})
    out = tmp_path / "pdfs"
    assert main([str(export), "-o", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == [
        "First-note-digital.pdf",
        "First-note-print.pdf",
        "Second-note-digital.pdf",
        "Second-note-print.pdf",
    ]


def test_cli_selects_one_note_by_title_for_digital_output(tmp_path: Path) -> None:
    export = tmp_path / "export"
    write_note(export / "a", "# Field guide draft\n\nOld instructions\n", {})
    write_note(export / "b", "# Field guide\n\nNew instructions\n", {})
    out = tmp_path / "pdfs"
    args = [str(export), "--note", "Field guide", "--variant", "digital", "-o", str(out)]
    assert main(args) == 0
    pdf = out / "Field-guide-digital.pdf"
    assert list(out.iterdir()) == [pdf]
    with pymupdf.open(pdf) as doc:
        assert "New instructions" in doc[0].get_text()
        assert round(doc[0].rect.height / PT_PER_MM) < 297, "short digital page, not A4"


def test_cli_reports_no_matching_note(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    export = tmp_path / "export"
    write_note(export, "# Guide\n\nText\n", {})
    out = tmp_path / "pdfs"
    assert main([str(export), "--note", "Missing", "-o", str(out)]) == 2
    captured = capsys.readouterr()
    assert captured.err == "no note titled 'Missing'\n"
    assert not captured.out
    assert not list(out.glob("*.pdf"))


@pytest.mark.parametrize("multiple", [False, True])
def test_cli_keeps_print_sources_and_attachments(tmp_path: Path, multiple: bool) -> None:
    export = tmp_path / "export"
    build = tmp_path / "build"
    notes = ["First note", "Second note"] if multiple else ["First note"]
    for i, title in enumerate(notes):
        write_note(
            export / title,
            f"# {title}\n\n![shot](<./attachments/shot.png>)\n",
            {"shot.png": synthetic_screenshot(width=400 + i)},
        )
    args = [str(export), "-o", str(tmp_path / "pdfs"), "--keep-build", str(build)]
    assert main([*args, "--variant", "print"]) == 0
    image = Path("attachments/shot.png")
    for title in notes:
        root = build / slugify(title) if multiple else build
        kept = root / "print"
        assert title in (kept / "main.typ").read_text(encoding="utf-8")
        assert (kept / "template.typ").stat().st_size > 0
        assert (kept / image).read_bytes() == (export / title / image).read_bytes()


@pytest.mark.parametrize("flags", [[], ["-v"], ["--verbose"]])
def test_cli_single_markdown_file_and_verbose_sizing(tmp_path: Path, flags: list[str]) -> None:
    note = write_note(
        tmp_path / "note",
        "# Guide\n\n![shot](<./attachments/shot.png>)\n",
        {"shot.png": synthetic_screenshot()},
    )
    (note.parent / "other.md").write_text("# Other\n", encoding="utf-8")
    # Pytest configures the root logger, so exercise the CLI's logging in a fresh process.
    result = subprocess.run(
        [sys.executable, "-m", "guideprint.cli", str(note), *flags, "--variant", "print"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert (b"shot.png: 400x300 px" in result.stderr) == bool(flags)
    assert list(tmp_path.glob("*.pdf")) == [tmp_path / "Guide-print.pdf"]


def test_cli_keeps_both_variants_and_sources_for_colliding_titles(tmp_path: Path) -> None:
    export = tmp_path / "export"
    write_note(export / "a", '---\ntitle: "Setup?"\n---\n\nAlpha\n', {})
    write_note(export / "b", "---\ntitle: Setup-2\n---\n\nBravo\n", {})
    write_note(export / "c", '---\ntitle: "Setup!"\n---\n\nCharlie\n', {})
    write_note(export / "d", "---\ntitle: setup\n---\n\nDelta\n", {})
    out = tmp_path / "pdfs"
    build = tmp_path / "build"
    assert main([str(export), "-o", str(out), "--keep-build", str(build)]) == 0

    expected = {"Setup": "Alpha", "Setup-2": "Bravo", "Setup-3": "Charlie", "setup-4": "Delta"}
    for slug, text in expected.items():
        for variant in ("print", "digital"):
            assert text in "".join(_page_texts(out / f"{slug}-{variant}.pdf"))
            source = build / slug / variant / "main.typ"
            assert text in source.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        (flag, value)
        for flag in ("--barcode-width", "--font-size", "--default-dpi", "--max-image-height")
        for value in ("0", "-1", "nan", "inf", "-inf")
    ]
    + [
        ("--max-image-height", "1.01"),
        ("--margin", "-1"),
        ("--margin", "nan"),
        ("--margin", "inf"),
    ],
)
def test_cli_rejects_invalid_layout_values(
    flag: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["missing.md", f"{flag}={value}"])
    assert exc.value.code == 2
    assert flag in capsys.readouterr().err


@pytest.mark.parametrize(
    "paper,margin",
    [
        ("a5", "102"),
        ("a5", "80"),
        ("a5", "74"),
        ("a4", "200"),
        ("us-letter", "137"),
        ("us-letter", "110"),
    ],
)
def test_cli_rejects_margin_without_text_area(
    paper: str, margin: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["missing.md", "--paper", paper, "--margin", margin])
    assert exc.value.code == 2
    assert "--margin" in capsys.readouterr().err


@pytest.mark.parametrize("paper,margin", [("a3", "0"), ("a3", "102"), ("a5", "73")])
def test_cli_accepts_layout_boundaries(
    example_zip: Path, tmp_path: Path, paper: str, margin: str
) -> None:
    args = ["--paper", paper, "--margin", margin, "--max-image-height", "1"]
    assert main([str(example_zip), "-o", str(tmp_path), "--variant", "print", *args]) == 0


def test_cli_rejects_unknown_input(tmp_path: Path) -> None:
    bogus = tmp_path / "x.txt"
    bogus.write_text("nope")
    assert main([str(bogus)]) == 2


@pytest.mark.parametrize(
    ("name", "message"), [("missing.md", "not found"), ("broken.zip", "invalid zip archive")]
)
def test_cli_reports_unreadable_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, message: str
) -> None:
    source = tmp_path / name
    if name == "broken.zip":
        source.write_bytes(b"PK\x03\x04")
    assert main([str(source)]) == 2
    assert capsys.readouterr().err == f"{source}: {message}\n"


def test_slugify() -> None:
    assert slugify("Range guide 2021") == "Range-guide-2021"
    assert slugify("  ///  ") == "note"


def test_uppercase_pdf_file(example_zip: Path, tmp_path: Path) -> None:
    target = tmp_path / "Guide.PDF"
    assert main([str(example_zip), "-o", str(target), "--variant", "print"]) == 0
    assert not target.exists()
    assert (tmp_path / "Guide-print.PDF").is_file()
    assert not (tmp_path / "Guide-digital.PDF").exists()


def test_unknown_paper_size_is_rejected() -> None:
    with pytest.raises(ValueError, match=r"letter \(choose from a4, .*us-legal\)"):
        RenderOptions(paper="letter")
