# -*- coding: utf-8 -*-
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def use_fixture_data(monkeypatch):
    """Point the CLI at the synthetic data in tests/fixtures/. The real data
    lives in data/, is downloaded by scripts/fetch_data.py and is never
    committed, so the tests must not depend on it."""
    import cli

    monkeypatch.setattr(cli, "CSV_PATH", FIXTURES / "bydel_prices.csv")
    monkeypatch.setattr(cli, "SSB_CSV_PATH", FIXTURES / "ssb_oslo_index.csv")
    monkeypatch.setattr(cli, "FINN_CSV_PATH", FIXTURES / "finn_listings.csv")
    monkeypatch.setattr(cli, "FINN_DETAILS_PATH", FIXTURES / "finn_details.csv")
