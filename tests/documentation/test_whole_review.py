"""The links of the README work where the package index shows it, away from the repository."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SITE = "https://hydro-fetch-docs.daniel-lassiter.workers.dev/en/latest/"


def test_every_link_of_the_readme_is_absolute_and_each_page_of_the_site_it_names_exists():
    links = re.findall(r"\]\(([^)\s]+)", (ROOT / "README.md").read_text(encoding="utf-8"))
    listed = yaml.safe_load((ROOT / "docs" / "pages.yaml").read_text(encoding="utf-8"))
    pages = {row["page"].removesuffix(".md") + "/" for row in listed}
    named = [link.removeprefix(SITE) for link in links if link.startswith(SITE)]

    assert links and [link for link in links if not link.startswith("https://")] == []
    assert named and set(named) <= pages
