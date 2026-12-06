# -*- coding: utf-8 -*-
"""End-to-end integration tests on the real config.yaml and the synthetic
data in tests/fixtures/ (see conftest.py) — checks the spec's acceptance criteria directly
rather than the internal logic (already covered by test_evaluate.py and
test_project_growth.py)."""
from __future__ import annotations

import cli


def test_evaluate_with_all_qualitative_flags_applies_config_adjustments(capsys):
    rc = cli.main(
        [
            "evaluate", "--price", "4500000", "--sqm", "52", "--bydel", "Grünerløkka",
            "--floor", "3", "--elevator", "yes", "--balcony", "yes", "--built-year", "1998",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    # measured effects, centred on the share of flats that have them (config.yaml)
    assert "elevator +1%" in out
    assert "balcony +1%" in out
    assert "built before 2015 -7%" in out
    assert "Adjusted reference" in out
    assert "vs typical 58m²" in out  # Grünerløkka's own typical size from config.yaml


def test_evaluate_new_flags_from_real_config(capsys):
    rc = cli.main(
        [
            "evaluate", "--price", "6000000", "--sqm", "60", "--bydel", "Grünerløkka",
            "--floor", "5", "--view", "yes", "--parking", "yes", "--built-year", "2018",
            "--renovated", "yes",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    for label in ("high floor +3%", "open view +4%", "parking +3%", "built 2015+ +24%"):
        assert label in out
    assert "renovated" not in out.split("Adjusted reference")[1].split(":")[0]
    # the old flag name still works
    assert cli.main(["evaluate", "--price", "6000000", "--sqm", "60", "--bydel", "Grünerløkka",
                     "--top-floor-view", "yes"]) == 0
    assert "open view +4%" in capsys.readouterr().out


def test_project_returns_three_scenarios_and_disclaimer(capsys):
    rc = cli.main(["project", "--bydel", "Bjerke", "--horizon-months", "20"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Low scenario" in out
    assert "Central scenario" in out
    assert "High scenario" in out
    assert "fair off-plan" in out
    assert "Rough estimate" in out


def test_project_unknown_bydel_clean_error(capsys):
    rc = cli.main(["project", "--bydel", "Nowhere", "--horizon-months", "12"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "Unknown bydel" in captured.err
    assert "Traceback" not in captured.err


def test_sentrum_fallback_warning_shown(capsys):
    rc = cli.main(["evaluate", "--price", "5000000", "--sqm", "50", "--bydel", "Sentrum"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Oslo-wide average" in out


def test_disclaimer_present_on_every_evaluate_output(capsys):
    cli.main(["evaluate", "--price", "3000000", "--sqm", "45", "--bydel", "Alna"])
    out1 = capsys.readouterr().out
    cli.main(
        ["evaluate", "--price", "3000000", "--sqm", "45", "--bydel", "Alna", "--elevator", "yes"]
    )
    out2 = capsys.readouterr().out
    assert "Rough estimate" in out1
    assert "Rough estimate" in out2


def test_no_request_to_forbidden_sources_in_codebase():
    """Static guard: no paywalled valuation site may appear in the source
    code, and FINN.no only in scripts/fetch_finn.py, which is used with
    FINN.no's written permission (see README, "Data sources")."""
    import pathlib
    import re

    forbidden = ["eiendomsverdi.no", "boligenverdi.no", "boligensverdi.no"]
    finn_allowed = {"fetch_finn.py"}
    root = pathlib.Path(__file__).resolve().parent.parent
    offending = []
    for py_file in root.rglob("*.py"):
        if "tests" in py_file.parts or ".venv" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8").lower()
        for term in forbidden:
            if term in text:
                offending.append((py_file, term))
        # a FINN web address (not just the name, which output text may mention)
        if re.search(r"(//|www\.)finn\.no", text) and py_file.name not in finn_allowed:
            offending.append((py_file, "finn.no"))
    assert offending == []


def test_missing_data_gives_clear_message(capsys, monkeypatch, tmp_path):
    """Fresh clone, data not downloaded yet: a clear hint, no traceback."""
    monkeypatch.setattr(cli, "CSV_PATH", tmp_path / "bydel_prices.csv")
    for argv in (
        ["evaluate", "--price", "3000000", "--sqm", "45", "--bydel", "Alna"],
        ["project", "--bydel", "Alna", "--horizon-months", "12"],
    ):
        rc = cli.main(argv)
        captured = capsys.readouterr()
        assert rc == 1
        assert "fetch_data.py" in captured.err
        assert "Traceback" not in captured.err


def test_fetch_meta_created_from_scratch(tmp_path):
    from scripts.fetch_data import update_meta
    import json

    meta_path = tmp_path / "data" / "bydel_prices_meta.json"
    update_meta(meta_path, "nordvikbolig", rows=10)
    update_meta(meta_path, "ssb", quarters="2023K1-2026K2")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert set(meta["sources"]) == {"nordvikbolig", "ssb"}
    assert meta["sources"]["nordvikbolig"]["rows"] == 10
