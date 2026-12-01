"""The workflow templates call actions of this repository that exist, at @dev or at one
release, and share the publication concurrency group."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = sorted((ROOT / "templates").glob("*.yml"))
USES = re.compile(r"uses: wireapp/wire-rm-actions/([^@\s]+)@(\S+)")


def test_there_are_templates():
    assert TEMPLATES


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_actions_exist_at_one_ref(template: Path):
    uses = USES.findall(template.read_text())
    assert uses
    for action, _ in uses:
        assert (ROOT / action / "action.yml").is_file(), f"{template.name}: no action {action}"
    assert len({ref for _, ref in uses}) == 1, f"{template.name}: several refs"


def test_the_repair_asks_to_accept_the_published_release():
    text = (ROOT / "templates" / "repair-publication.yml").read_text()
    assert "if-published: resume" in text


def test_the_repair_declares_the_release_with_its_date():
    text = (ROOT / "templates" / "repair-publication.yml").read_text()
    assert "released-at: ${{ steps.release.outputs.released-at }}" in text


def test_the_repair_reads_the_release_manager_urls_from_secrets_first():
    """An empty URL is skipped with a warning: a component that keeps the URLs in secrets
    would repair nothing with the variables alone."""
    text = (ROOT / "templates" / "repair-publication.yml").read_text()
    for name in ("RM_STAGING_URL", "RM_PROD_URL"):
        assert f"${{{{ secrets.{name} || vars.{name} }}}}" in text


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_publication_lock(template: Path):
    text = template.read_text()
    assert "group: publish-${{ github.repository }}" in text
    assert "cancel-in-progress: false" in text
