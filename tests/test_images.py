import struct
from pathlib import Path

import pytest
from PIL import ExifTags, Image, PngImagePlugin
from PIL.TiffImagePlugin import IFDRational, ImageFileDirectory_v2

from guideprint.images import (
    ImageInfo,
    _trusted_dpi,
    ensure_typst_readable,
    inspect_image,
    looks_like_barcode,
    name_scale,
    natural_width_mm,
)
from tests.conftest import synthetic_barcode, synthetic_photo, synthetic_screenshot


def test_barcode_is_recognised() -> None:
    assert looks_like_barcode(synthetic_barcode())
    assert looks_like_barcode(synthetic_barcode(width=1600, height=560, seed=5))


@pytest.mark.parametrize("mode", ["RGBA", "LA", "La"])
def test_black_bars_on_transparent_black_are_recognised(mode: str) -> None:
    bars = synthetic_barcode()
    image = Image.new("LA", bars.size, 0)
    image.putalpha(bars.point(lambda value: 255 - value))
    assert looks_like_barcode(image.convert(mode))


def test_palette_barcode_with_transparent_gaps(tmp_path: Path) -> None:
    image = synthetic_barcode().point(lambda value: int(value > 127))
    image.putpalette([0, 0, 0, 0, 0, 0])
    path = tmp_path / "barcode.png"
    image.save(path, transparency=1)
    assert inspect_image(path) == ImageInfo(600, 200, None, True)


def test_invisible_bars_are_not_a_barcode() -> None:
    image = synthetic_barcode().convert("RGBA")
    image.putalpha(0)
    assert not looks_like_barcode(image)


def test_screenshot_and_photo_are_not_barcodes() -> None:
    assert not looks_like_barcode(synthetic_screenshot())
    assert not looks_like_barcode(synthetic_photo())


def test_portrait_and_tiny_pictures_are_not_barcodes() -> None:
    assert not looks_like_barcode(synthetic_barcode().rotate(90, expand=True))
    assert not looks_like_barcode(Image.new("L", (30, 8), 0))


def test_inspect_reads_dpi_only_when_trustworthy(tmp_path: Path) -> None:
    trusted = tmp_path / "trusted.png"
    synthetic_screenshot().save(trusted, dpi=(154, 154))
    info = inspect_image(trusted)
    assert info == ImageInfo(400, 300, 154.0, False)

    jfif_default = tmp_path / "default.jpg"
    synthetic_screenshot().save(jfif_default, dpi=(72, 72))
    assert inspect_image(jfif_default) == ImageInfo(400, 300, None, False)


@pytest.mark.parametrize("value", [IFDRational(0, 0), float("inf"), float("-inf"), float("nan")])
def test_unusable_dpi_is_ignored(value: object) -> None:
    assert _trusted_dpi((value, value)) is None


def test_dpi_conversion_with_a_zero_denominator_is_ignored() -> None:
    class BrokenResolution:
        def __float__(self) -> float:
            raise ZeroDivisionError

    assert _trusted_dpi((BrokenResolution(), 96)) is None


def test_inspect_uses_exif_orientation_and_keeps_dpi(tmp_path: Path) -> None:
    photo = tmp_path / "phone.jpg"
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6  # 90 degrees clockwise.
    synthetic_screenshot(1200, 600).save(photo, exif=exif, dpi=(150, 150))
    info = inspect_image(photo)
    assert info == ImageInfo(600, 1200, 150.0, False)
    assert info.aspect == 0.5


def test_inspect_recognises_barcode_in_exif_orientation(tmp_path: Path) -> None:
    photo = tmp_path / "barcode.jpg"
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    synthetic_barcode().transpose(Image.Transpose.ROTATE_90).save(photo, exif=exif)
    assert inspect_image(photo) == ImageInfo(600, 200, None, True)


@pytest.mark.parametrize("suffix", [".png", ".webp"])
def test_damaged_exif_leaves_the_picture_as_stored(tmp_path: Path, suffix: str) -> None:
    source = tmp_path / f"photo{suffix}"
    synthetic_screenshot().save(source, exif=b"Exif\0\0not a TIFF header")
    assert inspect_image(source) == ImageInfo(400, 300, None, False)
    unsupported = source.rename(tmp_path / "photo.unknown")
    written = ensure_typst_readable(unsupported, tmp_path / "out" / unsupported.name)
    assert inspect_image(written) == ImageInfo(400, 300, None, False)


def test_damage_elsewhere_in_exif_keeps_the_orientation(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    # Orientation 6, then a pointer to more EXIF data at the impossible offset -1.
    entries = struct.pack("<HHIHH", 0x0112, 3, 1, 6, 0) + struct.pack("<HHIi", 0x8769, 9, 1, -1)
    exif = b"Exif\0\0II*\0\x08\0\0\0\x02\0" + entries + b"\0\0\0\0"
    synthetic_screenshot().save(photo, exif=exif)
    assert inspect_image(photo) == ImageInfo(300, 400, None, False)


def test_inspect_ignores_orientation_outside_exif_like_typst(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    camera = Image.Exif()
    camera[ExifTags.Base.Make] = "Camera"  # Pillow reads the XMP while opening the file.
    xmp = b'<rdf:Description tiff:Orientation="6"/>'
    synthetic_screenshot().save(photo, exif=camera, xmp=xmp)
    assert inspect_image(photo) == ImageInfo(400, 300, None, False)

    screenshot = tmp_path / "screenshot.png"
    text = PngImagePlugin.PngInfo()
    text.add_text("Raw profile type exif", "\nexif\n       5\n12345\n")
    synthetic_screenshot().save(screenshot, pnginfo=text)
    assert inspect_image(screenshot) == ImageInfo(400, 300, None, False)


def test_inspect_returns_none_for_undecodable(tmp_path: Path) -> None:
    bogus = tmp_path / "x.png"
    bogus.write_bytes(b"not an image")
    assert inspect_image(bogus) is None


def test_natural_width_uses_dpi_then_css_default_then_retina_suffix() -> None:
    assert natural_width_mm(ImageInfo(384, 100, 192.0, False), "a.png") == 50.8
    assert natural_width_mm(ImageInfo(384, 100, None, False), "a.png") == 101.6
    assert natural_width_mm(ImageInfo(384, 100, None, False), "a@2x.png") == 50.8
    assert name_scale("shot@3x.png") == 3.0
    assert name_scale("shot.png") == 1.0


def test_zero_scale_uses_the_unscaled_width() -> None:
    assert name_scale("shot@0x.png") == 1.0
    assert natural_width_mm(ImageInfo(384, 100, None, False), "shot@0x.png") == 101.6


def test_unsupported_format_is_converted_to_png(tmp_path: Path) -> None:
    source = tmp_path / "shot.bmp"
    synthetic_screenshot().save(source)
    written = ensure_typst_readable(source, tmp_path / "out" / "shot.bmp")
    assert written.suffix == ".png"
    assert inspect_image(written) == ImageInfo(400, 300, None, False)


def test_png_conversion_applies_exif_orientation_once(tmp_path: Path) -> None:
    # A .jfif takes the conversion path and Pillow leaves its rotation to us.
    source = tmp_path / "photo.jfif"
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    synthetic_screenshot().save(source, format="JPEG", exif=exif, dpi=(150, 150))
    written = ensure_typst_readable(source, tmp_path / "out" / source.name)
    with Image.open(written) as image:
        assert image.size == (300, 400)
        assert ExifTags.Base.Orientation not in image.getexif()
    assert inspect_image(written) == ImageInfo(300, 400, 150.0, False)


def test_cmyk_tiff_is_converted_to_rgb_png_with_dpi(tmp_path: Path) -> None:
    source = tmp_path / "photo.tif"
    Image.new("CMYK", (100, 100), (0, 255, 255, 0)).save(source, dpi=(300, 300))
    written = ensure_typst_readable(source, tmp_path / "out" / "photo.tif")
    assert written.suffix == ".png"
    assert inspect_image(written) == ImageInfo(100, 100, 300.0, False)
    with Image.open(written) as image:
        assert image.mode == "RGB"
        assert image.getpixel((0, 0)) == (255, 0, 0)


@pytest.mark.parametrize(
    ("x_resolution", "y_resolution"),
    [
        (IFDRational(0, 0), IFDRational(0, 0)),
        (IFDRational(0, 0), IFDRational(96, 1)),
        (IFDRational(4294967295, 1), IFDRational(4294967295, 1)),
        (IFDRational(96, 1), IFDRational(4294967295, 1)),
    ],
)
def test_tiff_with_unusable_resolution_is_converted_without_density(
    tmp_path: Path, x_resolution: IFDRational, y_resolution: IFDRational
) -> None:
    source = tmp_path / "shot.tif"
    tags = ImageFileDirectory_v2()
    tags[282] = x_resolution  # XResolution
    tags[283] = y_resolution  # YResolution
    tags[296] = 2  # inches
    Image.new("RGB", (40, 20)).save(source, tiffinfo=tags)
    written = ensure_typst_readable(source, tmp_path / "out" / "shot.tif")
    assert written.suffix == ".png"
    with Image.open(written) as image:
        assert image.size == (40, 20)
        assert "dpi" not in image.info


def test_tiff_with_valid_resolution_keeps_its_density(tmp_path: Path) -> None:
    source = tmp_path / "shot.tif"
    tags = ImageFileDirectory_v2()
    tags[282] = tags[283] = IFDRational(96, 1)
    tags[296] = 2  # inches
    Image.new("RGB", (40, 20)).save(source, tiffinfo=tags)
    written = ensure_typst_readable(source, tmp_path / "out" / "shot.tif")
    with Image.open(written) as image:
        assert image.info["dpi"] == pytest.approx((96.0, 96.0), abs=0.1)


def test_grayscale_tiff_keeps_16_bit_samples(tmp_path: Path) -> None:
    source = tmp_path / "scan.tif"
    Image.new("I;16", (10, 10), 1024).save(source)
    written = ensure_typst_readable(source, tmp_path / "out" / "scan.tif")
    assert written.suffix == ".png"
    with Image.open(written) as image:
        assert image.getpixel((0, 0)) == 1024


def test_palette_tiff_keeps_transparency(tmp_path: Path) -> None:
    source = tmp_path / "overlay.tif"
    overlay = Image.new("PA", (10, 10), (1, 40))
    overlay.putpalette([0, 0, 0, 255, 0, 0])
    overlay.save(source)
    written = ensure_typst_readable(source, tmp_path / "out" / "overlay.tif")
    assert written.suffix == ".png"
    with Image.open(written) as image:
        assert image.getpixel((0, 0)) == (255, 0, 0, 40)


def test_supported_format_is_copied_unchanged(tmp_path: Path) -> None:
    source = tmp_path / "shot.png"
    synthetic_screenshot().save(source)
    written = ensure_typst_readable(source, tmp_path / "out" / "shot.png")
    assert written.read_bytes() == source.read_bytes()
