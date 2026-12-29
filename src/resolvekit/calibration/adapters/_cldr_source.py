"""CLDR version constants, zip download and territory reading.

Used by ``cldr.py`` and ``multilingual_names.py``.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

CLDR_VERSION = "49.0.0"
CLDR_URL = (
    f"https://github.com/unicode-org/cldr-json/archive/refs/tags/{CLDR_VERSION}.zip"
)
# Pinned hash for the immutable GitHub tag archive above.
# Recompute with: shasum -a 256 <cached-file>
_CLDR_ZIP_SHA256 = (
    "sha256:46d86bc4e2978811efd9ec73d61651f5ec575e2ab042bfa673239fde24e38163"
)

# Languages used to seed CLDR calibration training pairs:
# six UN official languages plus German, Portuguese, Italian and Japanese.
DEFAULT_LANGUAGES = ["en", "es", "fr", "de", "ru", "zh", "ar", "pt", "it", "ja"]


def download_cldr_zip(cache_dir: Path | None) -> Path:
    """Download the pinned CLDR zip, or reuse the cached copy."""
    import pooch

    kwargs: dict[str, Any] = {"url": CLDR_URL, "known_hash": _CLDR_ZIP_SHA256}
    if cache_dir is not None:
        kwargs["path"] = cache_dir
    path = pooch.retrieve(**kwargs)
    if isinstance(path, list):
        path = path[0]
    return Path(path)


def read_cldr_territories(zip_path: Path, lang: str) -> dict[str, str]:
    """Read {code: name} from territories.json for *lang*.

    Raises:
        KeyError: If the zip has no territory names for *lang*.
    """
    territory_path = (
        f"cldr-json-{CLDR_VERSION}/cldr-json/cldr-localenames-full/"
        f"main/{lang}/territories.json"
    )
    with zipfile.ZipFile(zip_path) as zf:
        data = json.loads(zf.read(territory_path))
    return data["main"][lang]["localeDisplayNames"]["territories"]
