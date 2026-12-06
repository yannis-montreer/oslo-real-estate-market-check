# -*- coding: utf-8 -*-
"""FINN.no source: page decoding, row building, snapshots and comparison.
All inputs are synthetic; no network access."""
from __future__ import annotations

import csv
import json

import cli
from scripts import fetch_finn, finn_reference


def _turbo_page(docs: list[dict], last_page: int = 3) -> str:
    """A search page: {"results": {"docs": [...], "metadata": {...}}}."""
    return _turbo_html({"loaderData": {"results": {"docs": docs, "metadata": {"paging": {"last": last_page}}}}})


def _turbo_html(payload_obj: dict) -> str:
    """Encode an object the way React Router's turbo-stream does (flat
    array, objects as {"_<key index>": <value index>})."""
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

    enc(payload_obj)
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


AD_PAGE = {"loaderData": {"routes/realestate/item/homes-ad": {"objectData": {
    "ad": {
        "title": "Lys 3-roms", "propertyType": "Leilighet", "ownershipType": "Andel ",
        "floor": 4, "constructionYear": 1974, "rooms": 3, "bedrooms": 2,
        "size": {"usable": 103, "usableAreaI": 86, "usableAreaE": 4, "openArea": 2},
        "plot": {"area": 11927, "owned": True},
        "energyLabel": {"class": "C"},
        "price": {"suggestion": 3_000_000, "total": 3_833_447, "collectiveDebt": 823_951,
                  "collectiveAssets": 21_070, "salesCostSum": 9_496, "taxValue": 765_615},
        "sharedCost": {"amount": 8474},
        "facilities": ["Heis", "Balkong/Terrasse"],
        "cadastres": [{"municipalityNumber": 301, "landNumber": 96, "titleNumber": 76}],
        "contact": [{"mobile": "000 00 000"}],
        "disposed": False,
    },
    "meta": {"edited": "2026-11-30T10:26+01:00", "disposed": {"label": "Solgt", "value": False}},
}}}}


def test_detail_row_reads_public_facts_only():
    row = fetch_finn.detail_row(_turbo_html(AD_PAGE), "479868320", "2026-12-06")
    assert row["floor"] == 4 and row["construction_year"] == 1974
    assert row["bra_i"] == 86 and row["energy_label"] == "C"
    assert row["collective_debt"] == 823_951 and row["tax_value"] == 765_615
    assert row["ownership_type"] == "Andel"
    assert row["facilities"] == "Heis|Balkong/Terrasse"
    assert row["cadastre"] == "301-96-76"
    assert row["disposed"] == "no"
    assert set(row) == set(fetch_finn.DETAIL_FIELDS)
    assert "000 00 000" not in json.dumps(row)  # contact details never stored


def test_detail_row_fails_cleanly_on_unknown_page():
    import pytest
    with pytest.raises(fetch_finn.FinnShapeError):
        fetch_finn.detail_row("<html></html>", "1", "2026-12-06")


def test_details_append_and_resume(tmp_path):
    path = tmp_path / "details.csv"
    row = fetch_finn.detail_row(_turbo_html(AD_PAGE), "1", "2026-12-06")
    fetch_finn.append_detail(path, row)
    fetch_finn.append_detail(path, {**row, "finnkode": "2"})
    assert fetch_finn.known_detail_codes(path) == {"1", "2"}
    fetch_finn.append_detail(path, {**row, "floor": 5})  # refresh replaces, no duplicate
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert [r["floor"] for r in rows if r["finnkode"] == "1"] == ["5"]


def test_pause_picks_from_3_0_to_5_0_in_tenths():
    import random
    pause = fetch_finn.make_pause({}, random.Random(1))
    assert pause.choices[0] == 3.0 and pause.choices[-1] == 5.0
    assert len(pause.choices) == 21
    slept = [pause(sleep=lambda d: None) for _ in range(2000)]
    assert set(slept) <= set(pause.choices)
    assert len(set(slept)) == 21  # every value can come up, not a fixed increment
    assert all(round(d * 10) == d * 10 for d in [round(x, 1) for x in slept])


def test_write_snapshot_with_only_keeps_other_areas(tmp_path):
    path = tmp_path / "finn.csv"
    a = fetch_finn.listing_to_row(DOC, "Furuset", "Alna", "2026-12-06")
    b = {**fetch_finn.listing_to_row(DOC, "Romsås", "Grorud", "2026-12-06"), "finnkode": "456"}
    fetch_finn.write_snapshot(path, [a, b], "2026-12-06")
    assert fetch_finn.write_snapshot(path, [b], "2026-12-06", areas={"Romsås"}) == 2
