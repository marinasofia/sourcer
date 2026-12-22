"""Code, comments and tests speak of the candidate, never of one person as she or her."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PERSONAL = re.compile(r"\b(she|her|hers|herself|marina)\b", re.IGNORECASE)


def test_no_personal_pronouns_in_code_comments_or_tests() -> None:
    found = []
    for path in sorted([*ROOT.glob("sourcer/**/*.py"), *ROOT.glob("tests/**/*.py")]):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text()
        for n, line in enumerate(text.splitlines(), 1):
            if PERSONAL.search(line) and "GENDERED" not in line:
                found.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()[:80]}")
    assert not found, "say the candidate, not she or her:\n" + "\n".join(found)
