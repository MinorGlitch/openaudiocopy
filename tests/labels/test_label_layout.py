"""Disc label geometry, design limits, saved settings and image processing."""

from pathlib import Path

import numpy as np
import pytest

from openaudiocopy.application.disc_labels import sheet_templates
from openaudiocopy.core.labels.design import LabelDesign, SourceCircle
from openaudiocopy.core.labels.geometry import Media, SheetLayout, media
from openaudiocopy.core.labels.imaging import adjust_colours, find_disc
from openaudiocopy.core.labels.saved import (
    Alignment,
    alignment,
    used_labels,
    with_alignment,
    with_used_labels,
)
from openaudiocopy.core.labels.templates import bundled_templates, parse_template


def test_the_printable_ring_must_lie_on_the_disc() -> None:
    assert media("hub").inner == 22.0 and media("standard").inner == 41.0
    with pytest.raises(ValueError):
        Media("wide", "Too wide", outer=125.0, inner=22.0)
    with pytest.raises(ValueError):
        Media("inside out", "Inside out", outer=40.0, inner=60.0)


def test_the_built_in_sheet_templates_load() -> None:
    layouts = {layout.key: layout for layout in bundled_templates()}

    assert set(layouts) == {"a4-2", "letter-2", "herma-4460"}
    for layout in layouts.values():
        # Each label prints on its own ring: the label round its hole.
        assert (layout.media.outer, layout.media.inner) == (
            layout.diameter,
            layout.hole,
        )


def test_herma_4460_follows_its_punch_template() -> None:
    herma = next(item for item in bundled_templates() if item.key == "herma-4460")

    assert herma.page == (210.0, 297.0)
    assert (herma.diameter, herma.hole) == (116.0, 18.5)
    assert herma.products == ("HERMA 4460", "HERMA 5115", "HERMA 8624")
    # 47 mm from the sides, 16.5 mm from the top and bottom, 32 mm apart.
    (x1, y1), (x2, y2) = herma.centres
    assert x1 - 58 == 47 and 210 - (x1 + 58) == 47
    assert y1 - 58 == 16.5 and 297 - (y2 + 58) == 16.5
    assert (y2 - 58) - (y1 + 58) == 32


TEMPLATE = b"""{
  "name": "My sheet",
  "page": [210, 297],
  "label": {"diameter": 116, "hole": 18.5},
  "centres": [[105, 74.5], [105, 222.5]]
}"""


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        (b'"page": [210, 297],', b"", "lacks page"),
        (b'"hole": 18.5', b'"hole": 18.5, "x": 1', "needs exactly"),
        (b"[105, 222.5]", b"[105, 100]", "overlap"),
        (b"[[105, 74.5], [105, 222.5]]", b"[[20, 74.5]]", "lie on the page"),
        (b'"name": "My sheet"', b'"name": "My sheet", "ink": 1', "Unknown"),
        (b'"hole": 18.5', b'"hole": 110', "leave a ring"),
    ],
)
def test_a_template_that_cannot_print_says_why(
    old: bytes, new: bytes, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        parse_template("mine", TEMPLATE.replace(old, new))
    with pytest.raises(ValueError, match="lowercase"):
        parse_template("My Sheet", TEMPLATE)


def test_user_templates_join_the_built_in_ones(tmp_path: Path) -> None:
    (tmp_path / "my-sheet.json").write_bytes(TEMPLATE)
    (tmp_path / "broken.json").write_bytes(b"{not json")
    (tmp_path / "notes.txt").write_text("not a template")

    found = sheet_templates(tmp_path)

    keys = [layout.key for layout in found.layouts]
    assert keys[-1] == "user-my-sheet"
    assert "herma-4460" in keys
    assert found.problems == (
        "broken.json: The template is not valid JSON: "
        "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)",
    )
    assert isinstance(found.layouts[-1], SheetLayout)
    assert sheet_templates(None).layouts == bundled_templates()


def test_a_design_refuses_values_that_cannot_print() -> None:
    LabelDesign(zoom=2.0, rotation=-90, brightness=100, text="Album")
    for changes in (
        {"zoom": 0.0},
        {"rotation": 270.0},
        {"background": "white"},
        {"contrast": 101},
        {"font_size": 20.0},
    ):
        with pytest.raises(ValueError):
            LabelDesign(**changes)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        SourceCircle(x=0.5, y=0.5, radius=0.0)


def test_alignment_and_used_labels_are_kept_per_printer_and_sheet() -> None:
    saved = with_alignment("", "Tray", "disc", Alignment(1.5, -0.5))
    saved = with_alignment(saved, "Laser", "a4-2", Alignment(-2.0, 0.0))
    assert alignment(saved, "Tray", "disc") == Alignment(1.5, -0.5)
    assert alignment(saved, "Laser", "a4-2") == Alignment(-2.0, 0.0)
    assert alignment(saved, "Tray", "a4-2") == Alignment()

    used = with_used_labels("", "a4-2", frozenset({0}))
    assert used_labels(used, "a4-2") == {0}
    assert used_labels(with_used_labels(used, "a4-2", frozenset()), "a4-2") == set()
    with pytest.raises(ValueError):
        Alignment(11.0, 0.0)


@pytest.mark.parametrize(
    "damaged", ["{", "[]", '{"disc|Tray": "far"}', '{"a4-2": [99]}']
)
def test_damaged_saved_text_reads_as_nothing_saved(damaged: str) -> None:
    assert alignment(damaged, "Tray", "disc") == Alignment()
    assert used_labels(damaged, "a4-2") == set()


def test_colour_adjustment_keeps_alpha_and_neutral_settings_change_nothing() -> None:
    pixels = np.array([[[100, 150, 200, 77]]], dtype=np.uint8)
    assert adjust_colours(pixels, 0, 0, 0) is pixels

    brighter = adjust_colours(pixels, 20, 0, 0)
    assert (brighter[..., :3] > pixels[..., :3]).all() and brighter[0, 0, 3] == 77
    grey = adjust_colours(pixels, 0, 0, -100)
    assert len(set(grey[0, 0, :3].tolist())) == 1
    flat = adjust_colours(pixels, 0, -100, 0)
    assert (flat[0, 0, :3] == 128).all()


def photo(width: int, height: int, x: int, y: int, radius: int) -> np.ndarray:
    rows, columns = np.mgrid[0:height, 0:width]
    distance = np.hypot(columns - x, rows - y)
    image = np.full((height, width), 200.0)
    inside = distance < radius
    image[inside] = 90 + 60 * np.sin(columns[inside] / 37.0)
    image[distance < radius * 0.12] = 230
    return image + np.random.default_rng(7).normal(0, 8, image.shape)


@pytest.mark.parametrize(
    "disc", [(600, 600, 312, 294, 258), (1200, 900, 640, 430, 400)]
)
def test_the_disc_is_found_in_a_photo_of_it(
    disc: tuple[int, int, int, int, int],
) -> None:
    width, height, x, y, radius = disc

    found = find_disc(photo(*disc))

    assert found is not None
    assert abs(found.x * width - x) <= 0.02 * width
    assert abs(found.y * height - y) <= 0.02 * height
    assert abs(found.radius * width - radius) <= 0.03 * radius


def test_a_picture_without_a_disc_gives_none() -> None:
    noise = np.random.default_rng(3).normal(120, 3, (400, 400))
    assert find_disc(noise) is None
    assert find_disc(np.zeros((300, 300))) is None
