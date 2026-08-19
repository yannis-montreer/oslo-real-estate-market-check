# -*- coding: utf-8 -*-
"""Tests d'intégration bout-en-bout sur les vraies config.yaml / data/*.csv
livrées avec le projet — vérifie directement les critères d'acceptation du
spec plutôt que la logique interne (déjà couverte par test_evaluate.py et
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
    assert "ascenseur +3%" in out
    assert "balcon +4%" in out
    assert "Référence ajustée" in out


def test_project_returns_three_scenarios_and_disclaimer(capsys):
    rc = cli.main(["project", "--bydel", "Bjerke", "--horizon-months", "20"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Scénario bas" in out
    assert "Scénario central" in out
    assert "Scénario haut" in out
    assert "Estimation grossière" in out


def test_project_unknown_bydel_clean_error(capsys):
    rc = cli.main(["project", "--bydel", "Nowhere", "--horizon-months", "12"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "Bydel inconnu" in captured.err
    assert "Traceback" not in captured.err


def test_sentrum_fallback_warning_shown(capsys):
    rc = cli.main(["evaluate", "--price", "5000000", "--sqm", "50", "--bydel", "Sentrum"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "moyenne Oslo globale" in out


def test_disclaimer_present_on_every_evaluate_output(capsys):
    cli.main(["evaluate", "--price", "3000000", "--sqm", "45", "--bydel", "Alna"])
    out1 = capsys.readouterr().out
    cli.main(
        ["evaluate", "--price", "3000000", "--sqm", "45", "--bydel", "Alna", "--elevator", "yes"]
    )
    out2 = capsys.readouterr().out
    assert "Estimation grossière" in out1
    assert "Estimation grossière" in out2


def test_no_request_to_forbidden_sources_in_codebase():
    """Garde-fou statique : aucune référence à Finn.no ou aux sites à paywall
    connus ne doit apparaître dans le code source du projet."""
    import pathlib

    forbidden = ["finn.no", "eiendomsverdi.no", "boligenverdi.no", "boligensverdi.no"]
    root = pathlib.Path(__file__).resolve().parent.parent
    offending = []
    for py_file in root.rglob("*.py"):
        if "tests" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8").lower()
        for term in forbidden:
            if term in text:
                offending.append((py_file, term))
    assert offending == []
