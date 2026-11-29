"""Every `file:line` reference in SAFETY.md must still point at the symbol it names."""
import re
from pathlib import Path

REF = re.compile(r"`(src/mtt/[a-z_]+\.py):(\d+)` \(`([^`]+)`\)")


def test_every_line_reference_in_safety_md_points_at_its_symbol():
    refs = REF.findall(Path("SAFETY.md").read_text())
    assert len(refs) >= 19
    for path, line, symbol in refs:
        lines = Path(path).read_text().splitlines()
        assert 1 <= int(line) <= len(lines), (path, line)
        assert symbol in lines[int(line) - 1], f"{path}:{line} no longer holds {symbol!r}: {lines[int(line) - 1]!r}"


def test_no_file_line_reference_in_safety_md_lacks_a_symbol():
    text = Path("SAFETY.md").read_text()
    bare = re.findall(r"src/mtt/[a-z_]+\.py:\d+`(?! \()", text) + re.findall(r"`:\d+`", text)
    assert bare == []
