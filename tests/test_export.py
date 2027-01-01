import zipfile
from pathlib import Path

import pytest

from guideprint.export import load_export


def test_missing_markdown_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"missing\.md: not found"):
        load_export(tmp_path / "missing.md", tmp_path / "work")


def test_corrupt_zip_member_is_an_error(tmp_path: Path) -> None:
    archive = tmp_path / "broken.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("note.md", b"# Original")
    # Leave the directory intact so the checksum fails only when the note is read.
    archive.write_bytes(archive.read_bytes().replace(b"Original", b"Modified"))
    assert zipfile.is_zipfile(archive)
    with pytest.raises(ValueError, match=r"broken\.zip: invalid zip archive") as exc:
        load_export(archive, tmp_path / "work")
    assert isinstance(exc.value.__cause__, zipfile.BadZipFile)


def test_zip_slip_is_refused(tmp_path: Path) -> None:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../escape.md", "# no")
    with pytest.raises(ValueError, match="refusing"):
        load_export(archive, tmp_path / "work")


def test_export_without_notes_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="no markdown notes"):
        load_export(tmp_path / "empty", tmp_path / "work")
