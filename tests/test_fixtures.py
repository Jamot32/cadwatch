"""The committed fixtures/ directory (cadwatch demo --export-fixtures fixtures) still matches
CONTRACT.md and the demo's story, and reveals nothing about the machine that wrote it."""

from __future__ import annotations

from pathlib import Path

import pytest

import demo_checks
from cadwatch import demo

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
if not FIXTURES.is_dir():
    pytest.skip("no fixtures/ directory", allow_module_level=True)


def test_fixtures_match_the_contract():
    demo_checks.check_api(FIXTURES)


def test_fixtures_tell_the_current_demo_story():
    demo_checks.check_story(FIXTURES, demo.NOTES)


def test_fixture_events():
    demo_checks.check_events(FIXTURES)


def test_fixtures_reveal_no_local_path():
    demo_checks.check_private(FIXTURES)
