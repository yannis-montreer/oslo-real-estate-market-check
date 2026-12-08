# -*- coding: utf-8 -*-
"""Tests for scripts/same_property.py and `evaluate --address`, without network."""
from __future__ import annotations

import math

import pytest
import requests

import cli
from scripts import same_property as sp

CONFIG = {
    "adjustments": {"size_elasticity": 0.0},          # no size effect: easy numbers
    "same_property": {"shared_share": 0.5, "max_adjustment": 0.20},
}
INFO = sp.AddressInfo("Testveien 1", "301-999-1", ["H0101", "H0201"], 59.9, 10.7)


def _row(code, area="A", sqm=50, ppsqm=100_000, total=None):
    return {"finnkode": code, "finn_area": area, "sqm": str(sqm), "address": "Testveien 1, Oslo",
            "price_per_sqm_total": str(ppsqm), "total_price": str(total or ppsqm * sqm),
            "elevator": "no", "balcony": "no"}


def _detail(cad, floor="3"):
    return {"cadastre": cad, "floor": floor, "construction_year": "", "facilities": ""}


def test_property_key():
    assert sp.property_key("301-85-154-14") == "301-85-154"
    assert sp.property_key("0301-85-154") == "301-85-154"
    assert sp.property_key("301-85") is None
    assert sp.property_key("") is None


def test_compare_shrinks_the_building_gap():
    # area median 100 000; the property's two flats are asked 21% above it
    rows = [_row(str(i)) for i in range(5)] + [_row("p1", ppsqm=121_000), _row("p2", ppsqm=121_000)]
    details = {"p1": _detail("301-999-1-1"), "p2": _detail("301-999-1-2"), "0": _detail("301-5-5")}
    res = sp.compare(INFO, rows, details, CONFIG, None)
    assert [x.finnkode for x in res.listings] == ["p1", "p2"]
    assert res.listings[0].gap == pytest.approx(0.21)
    # n=2, s=0.5 -> weight 2/3 of log(1.21)
    assert res.weight == pytest.approx(2 / 3)
    assert res.adjustment == pytest.approx(math.exp(2 / 3 * math.log(1.21)) - 1)
    assert "+21% vs expected" in sp.format_same_property(res)


def test_compare_leaves_out_the_flat_being_evaluated_and_caps():
    rows = [_row(str(i)) for i in range(5)] + [_row("me", ppsqm=300_000), _row("p1", sqm=60, ppsqm=300_000)]
    details = {"me": _detail("301-999-1-1"), "p1": _detail("301-999-1-2")}
    res = sp.compare(INFO, rows, details, CONFIG, None, price=300_000 * 50, sqm=50)
    assert [x.is_this_flat for x in res.listings] == [True, False]
    assert res.adjustment == pytest.approx(0.20)              # capped
    assert "this listing, left out" in sp.format_same_property(res)


def test_compare_nothing_on_property():
    res = sp.compare(INFO, [_row("1")], {"1": _detail("301-1-1")}, CONFIG, None)
    assert res.listings == [] and res.adjustment is None
    assert "no correction" in sp.format_same_property(res)


def test_expected_uses_features_and_finn_floor():
    cfg = {"adjustments": {"ground_floor": -0.04, "shares": {"ground_floor": 0.0}}}
    # FINN floor 1 = ground floor = CLI floor 0
    assert sp.expected_per_sqm(_row("x"), _detail("", floor="1"), 100_000, cfg, None) == pytest.approx(96_000)
    assert sp.expected_per_sqm(_row("x"), _detail("", floor="2"), 100_000, cfg, None) == pytest.approx(100_000)


class _Resp:
    def __init__(self, doc):
        self.doc = doc

    def raise_for_status(self):
        pass

    def json(self):
        return self.doc


def test_lookup_address_parses_kartverket_answer():
    doc = {"adresser": [
        {"adressetekst": "Sinsenveien 27B", "kommunenummer": "0301", "gardsnummer": 83, "bruksnummer": 1},
        {"adressetekst": "Sinsenveien 27C", "kommunenummer": "0301", "gardsnummer": 83,
         "bruksnummer": 224, "bruksenhetsnummer": ["H0101", "H0401"],
         "representasjonspunkt": {"lat": 59.93, "lon": 10.78}},
    ]}
    seen = {}

    def get(url, params, headers, timeout):
        seen.update(params)
        return _Resp(doc)

    info = sp.lookup_address("Sinsenveien 27C", {"url": "u", "user_agent": "t"}, get)
    assert info.property_key == "301-83-224" and info.units == ["H0101", "H0401"]
    assert seen["kommunenummer"] == "0301"
    assert sp.lookup_address("x", {"url": "u", "user_agent": "t"}, lambda *a, **k: _Resp({"adresser": []})) is None


def test_cli_address_applies_same_property(monkeypatch, capsys):
    # fixtures: 1004-1006 share property 301-999-1 (tests/fixtures/finn_details.csv)
    monkeypatch.setattr(cli, "_lookup_address", lambda a, cfg: sp.AddressInfo(a, "301-999-1", [], None, None))
    rc = cli.main(["evaluate", "--price", "5300000", "--sqm", "50", "--bydel", "Grünerløkka",
                   "--address", "Testveien 1"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "same property (2 listings)" in out           # 1006 = this flat, left out
    assert "Same property: Testveien 1 = matrikkel 301-999-1" in out
    assert "this listing, left out" in out


def test_cli_address_failure_does_not_break_evaluate(monkeypatch, capsys):
    def boom(a, cfg):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(cli, "_lookup_address", boom)
    rc = cli.main(["evaluate", "--price", "5000000", "--sqm", "50", "--bydel", "Grünerløkka",
                   "--address", "Testveien 1"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "same-property comparison skipped (offline)" in captured.err
    assert "same property" not in captured.out.split("FINN.no")[0].lower()
