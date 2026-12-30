"""The README and the page of each engine must cover every check and option."""

import re
from pathlib import Path

import pytest

from dbhealth.cli import CHECKS, ORACLE_CHECKS, main

ROOT = Path(__file__).parents[1]
ENGINES = {"postgres": CHECKS, "oracle": ORACLE_CHECKS}


def section(text, heading):
    """From a heading to the next one of any level."""
    [found] = re.findall(rf"^#+ {re.escape(heading)}\n(.*?)(?=^#+ |\Z)", text, re.M | re.S)
    return found


def first_column(text):
    return re.findall(r"^\| `([^`]+)`", text, re.M)


@pytest.mark.parametrize("engine,heading", [("postgres", "PostgreSQL"), ("oracle", "Oracle")])
def test_readme_says_what_each_engine_monitors(engine, heading):
    assert first_column(section((ROOT / "README.md").read_text(), heading)) == list(ENGINES[engine])


@pytest.mark.parametrize("engine", ENGINES)
def test_page_lists_every_check_and_option(engine):
    page = (ROOT / f"docs/{engine}.md").read_text()
    documented = first_column(page)
    command = main.commands["check"].commands[engine]
    options = {option.opts[0] for option in command.params}
    checks = [name for name in documented if name in ENGINES[engine]]
    assert list(dict.fromkeys(checks)) == list(ENGINES[engine])  # one can have several rows
    assert {name.split()[0] for name in documented if name.startswith("--")} == options


def test_links_between_pages_work():
    pages = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *(ROOT / "docs").glob("*.md")]
    for page in pages:
        for target, anchor in re.findall(r"\]\((?!https?:)([^)#]*)(?:#([^)]*))?\)", page.read_text()):
            file = (page.parent / target).resolve() if target else page
            assert file.exists(), f"{page.name}: {target}"
            if anchor:
                headings = re.findall(r"^#+ (.*)$", file.read_text(), re.M)
                slugs = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                assert anchor in slugs, f"{page.name}: {target}#{anchor}"
