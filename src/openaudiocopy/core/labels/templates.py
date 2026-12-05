"""Label sheet templates: one JSON file per sheet layout.

The built-in templates ship in `sheets/`; users add their own in the same
format to their template folder. A template's file name, without `.json`,
is its key. The format::

    {
      "name": "HERMA 4460, 5115, 8624 (A4, 2 × Ø 116 mm)",
      "page": [210.0, 297.0],
      "label": {"diameter": 116.0, "hole": 18.5},
      "centres": [[105.0, 74.5], [105.0, 222.5]],
      "products": ["HERMA 4460"],
      "source": "Where the measurements come from."
    }

All lengths are millimetres; `centres` are measured from the page's top
left corner, one per label, in the order labels are used. `products` and
`source` may be left out.
"""

import json
import re
from importlib.resources import files

from .geometry import SheetLayout

# A template is a few hundred bytes; anything far larger is not one.
MAX_TEMPLATE_BYTES = 64 * 1024
FIELDS = {"name", "page", "label", "centres", "products", "source"}
REQUIRED = {"name", "page", "label", "centres"}


def parse_template(key: str, data: bytes) -> SheetLayout:
    """Read one template, or raise ValueError saying what is wrong with it."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", key):
        raise ValueError("Name the file with lowercase letters, digits, - _ or .")
    if len(data) > MAX_TEMPLATE_BYTES:
        raise ValueError("The template is too large")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"The template is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise ValueError("The template must be a JSON object")
    if missing := REQUIRED - document.keys():
        raise ValueError(f"The template lacks {', '.join(sorted(missing))}")
    if unknown := document.keys() - FIELDS:
        raise ValueError(f"Unknown template fields: {', '.join(sorted(unknown))}")

    label = document["label"]
    if not isinstance(label, dict) or set(label) != {"diameter", "hole"}:
        raise ValueError('"label" needs exactly "diameter" and "hole"')
    centres = document["centres"]
    if not isinstance(centres, list):
        raise ValueError('"centres" must be a list of [x, y] pairs')
    products = document.get("products", [])
    if not isinstance(products, list) or not all(
        isinstance(item, str) and 0 < len(item) <= 80 for item in products
    ):
        raise ValueError('"products" must be a list of product names')

    return SheetLayout(
        key=key,
        name=_text(document["name"], "name", 120),
        page=_pair(document["page"], "page"),
        centres=tuple(_pair(item, "centres") for item in centres),
        diameter=_number(label["diameter"], "label diameter"),
        hole=_number(label["hole"], "label hole"),
        products=tuple(products),
        source=_text(document.get("source", ""), "source", 400),
    )


def bundled_templates() -> tuple[SheetLayout, ...]:
    """The templates that ship with OpenAudioCopy, by name."""
    folder = files("openaudiocopy.core.labels").joinpath("sheets")
    layouts = [
        parse_template(entry.name.removesuffix(".json"), entry.read_bytes())
        for entry in folder.iterdir()
        if entry.name.endswith(".json")
    ]
    return tuple(sorted(layouts, key=lambda layout: layout.name.casefold()))


def _pair(value: object, field: str) -> tuple[float, float]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f'"{field}" needs pairs of two numbers')
    return _number(value[0], field), _number(value[1], field)


def _number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f'"{field}" must be a number of millimetres')
    return float(value)


def _text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f'"{field}" must be text of at most {limit} characters')
    return value
