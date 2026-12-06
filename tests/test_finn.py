# -*- coding: utf-8 -*-
"""FINN.no source: page decoding, row building, snapshots and comparison.
All inputs are synthetic; no network access."""
from __future__ import annotations

import csv
import json

import cli
from scripts import fetch_finn, finn_reference


def _turbo_page(docs: list[dict], last_page: int = 3) -> str:
    """Encode {"results": {"docs": [...], "metadata": {...}}} the way React
    Router's turbo-stream does (flat array, objects as {"_<key>": <value>})."""
    arr: list = []

    def enc(v):
        i = len(arr)
        if isinstance(v, dict):
            arr.append(None)
            obj = {}
            for k, val in v.items():
                ki = len(arr); arr.append(k)
                obj[f"_{ki}"] = enc(val)
            arr[i] = obj
        elif isinstance(v, list):
            arr.append(None)
            arr[i] = [enc(x) for x in v]
        elif v is None:
            return -5
        else:
            arr.append(v)
        return i

    enc({"loaderData": {"results": {"docs": docs, "metadata": {"paging": {"last": last_page}}}}})
    payload = json.dumps(json.dumps(arr))
    return f"<html><script>window.__reactRouterContext.streamController.enqueue({payload});</script></html>"


DOC = {
    "type": "realestate", "id": "123", "location": "Testgata 1, Oslo",
    "price_suggestion": {"amount": 4_000_000}, "price_total": {"amount": 4_400_000},
    "price_shared_cost": {"amount": 4000},
    "area_range": {"size_from": 50, "size_to": 50, "description": "size"},
    "owner_type_description": "Andel ", "number_of_bedrooms": 1,
    "features": ["has_elevator"], "coordinates": {"lat": 59.9, "lon": 10.8},
}


def test_extract_results_decodes_turbo_stream():
    project = {"type": "realestate_project", "id": "9", "area_range": {"size_from": 40, "size_to": 90}}
    docs, last = fetch_finn.extract_results(_turbo_page([DOC, project], last_page=7))
    assert last == 7
    assert [d["id"] for d in docs] == ["123", "9"]
    assert docs[0]["price_total"]["amount"] == 4_400_000
    assert docs[0]["coordinates"]["lon"] is not None


def test_extract_results_fails_cleanly_on_unknown_page():
    import pytest
    with pytest.raises(fetch_finn.FinnShapeError):
        fetch_finn.extract_results("<html>nothing here</html>")


def test_listing_to_row_uses_total_price_and_features():
    row = fetch_finn.listing_to_row(DOC, "Furuset", "Alna", "2026-12-06")
    assert row["price_per_sqm_total"] == 88_000
    assert row["elevator"] == "yes" and row["balcony"] == "no"
    assert row["owner_type"] == "Andel"
    assert row["bydel"] == "Alna"


def test_listing_to_row_skips_projects_and_size_ranges():
    assert fetch_finn.listing_to_row({**DOC, "type": "realestate_project"}, "a", "b", "d") is None
    ranged = {**DOC, "area_range": {"size_from": 40, "size_to": 90}}
    assert fetch_finn.listing_to_row(ranged, "a", "b", "d") is None
    assert fetch_finn.listing_to_row({**DOC, "price_suggestion": None, "price_total": None}, "a", "b", "d") is None


def test_write_snapshot_replaces_same_day_keeps_history(tmp_path):
    path = tmp_path / "finn.csv"
    r1 = fetch_finn.listing_to_row(DOC, "Furuset", "Alna", "2026-12-01")
    r2 = fetch_finn.listing_to_row(DOC, "Furuset", "Alna", "2026-12-06")
    assert fetch_finn.write_snapshot(path, [r1], "2026-12-01") == 1
    assert fetch_finn.write_snapshot(path, [r2], "2026-12-06") == 2
    assert fetch_finn.write_snapshot(path, [r2], "2026-12-06") == 2  # re-run same day
    with open(path, encoding="utf-8") as f:
        assert sorted(r["fetched_date"] for r in csv.DictReader(f)) == ["2026-12-01", "2026-12-06"]


def test_every_finn_area_maps_to_a_known_bydel():
    from scripts.data_access import canonical_bydel_names, load_config
    config = load_config(cli.CONFIG_PATH)
    known = set(canonical_bydel_names(config))
    mapped = {a["bydel"] for a in config["sources"]["finn"]["areas"].values() if a["bydel"]}
    assert mapped <= known
    assert known - mapped == set()  # every bydel gets FINN listings


def test_compare_uses_latest_snapshot_and_similar_size():
    rows = finn_reference.load_latest_snapshot(cli.FINN_CSV_PATH)
    assert {r["fetched_date"] for r in rows} == {"2026-02-01"}
    c = finn_reference.compare_with_listings(rows, "Grünerløkka", 50)
    assert c.n_bydel == 8
    assert c.n_similar == 6  # 40–60 m²
    assert c.median_similar == 107_000
    assert finn_reference.compare_with_listings(rows, "Bjerke", 50) is None


def test_compare_too_few_similar_falls_back_to_bydel():
    rows = finn_reference.load_latest_snapshot(cli.FINN_CSV_PATH)
    c = finn_reference.compare_with_listings(rows, "Alna", 65)
    assert c.median_similar is None
    text = finn_reference.format_comparison(c, 65 * 71_000, 65)
    assert "too few" in text and "vs whole bydel" in text


def test_evaluate_shows_finn_comparison(capsys):
    rc = cli.main(["evaluate", "--price", "5350000", "--sqm", "50", "--bydel", "Grünerløkka"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "FINN.no asking prices now" in out
    assert "107 000 NOK/m²" in out
    assert "this apartment: 107 000 NOK/m² (+0% vs similar size)" in out


def test_evaluate_without_finn_data_is_unchanged(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "FINN_CSV_PATH", tmp_path / "missing.csv")
    rc = cli.main(["evaluate", "--price", "5350000", "--sqm", "50", "--bydel", "Grünerløkka"])
    assert rc == 0
    assert "FINN.no" not in capsys.readouterr().out
