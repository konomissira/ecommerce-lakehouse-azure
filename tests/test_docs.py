import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]


def relative_links(path):
    for target in re.findall(r"\]\(([^)\s]+)\)", path.read_text()):
        if not re.match(r"^(https?:|mailto:|#)", target):
            yield target.split("#")[0]


def test_every_relative_link_in_the_docs_points_at_a_real_file():
    broken = [
        f"{doc.name} -> {target}"
        for doc in DOCS
        for target in relative_links(doc)
        if not (doc.parent / target).exists()
    ]
    assert broken == []


def test_the_readme_links_the_comparison():
    assert "(docs/comparison.md)" in (ROOT / "README.md").read_text()


def test_the_comparison_numbers_match_the_readme_summary():
    readme = (ROOT / "README.md").read_text()
    comparison = (ROOT / "docs" / "comparison.md").read_text()
    for number in ("£9.24", "52", "66", "271", "6–10 minutes"):
        assert number in readme and number in comparison, number
