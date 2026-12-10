"""Money must never drift into binary floating point."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def test_no_floats_in_source():
    files = list(SRC.rglob("*.py"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "float(" not in text, f"{path.name} calls float()"
        assert not re.search(r"\bREAL\b", text), f"{path.name} declares a REAL column"
