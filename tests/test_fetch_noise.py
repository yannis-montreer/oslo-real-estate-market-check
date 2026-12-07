# -*- coding: utf-8 -*-
"""Tests for scripts/fetch_noise.py, without network access."""
from __future__ import annotations

import csv

import requests

from scripts import fetch_noise as fn

CFG = {"wms_url": "https://example.test/ows", "layer": "L", "user_agent": "t",
       "request_delay_seconds": 1.0, "max_consecutive_failures": 2}


def _feature(level, unit="LDEN"):
    return {"properties": {"STØYINTERVALL": str(level), "STØYENHET": unit}}


def test_lden_takes_highest_band_and_zero_outside():
    assert fn.lden_from_response({"features": [_feature(65), _feature(70)]}) == 70
    assert fn.lden_from_response({"features": []}) == 0
    assert fn.lden_from_response({"features": [_feature(60, "LNIGHT")]}) == 0
    assert fn.lden_from_response({"features": [{"properties": {}}]}) == 0


def test_params_put_point_in_centre_lat_lon_order():
    p = fn.feature_info_params(CFG, 59.93, 10.78)
    s, w, n, e = map(float, p["bbox"].split(","))
    assert abs((s + n) / 2 - 59.93) < 1e-9 and abs((w + e) / 2 - 10.78) < 1e-9
    assert (p["i"], p["j"]) == (p["width"] // 2, p["height"] // 2)
    assert p["crs"] == "EPSG:4326" and p["version"] == "1.3.0"


class _Resp:
    def __init__(self, doc=None, fail=False):
        self.doc, self.fail = doc, fail

    def raise_for_status(self):
        if self.fail:
            raise requests.HTTPError("503")

    def json(self):
        return self.doc


def _listings(tmp_path, coords):
    path = tmp_path / "listings.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["finnkode", "lat", "lon"])
        w.writeheader()
        for i, (lat, lon) in enumerate(coords):
            w.writerow({"finnkode": i, "lat": lat, "lon": lon})
    return path


def test_run_caches_and_skips_known(tmp_path):
    lp = _listings(tmp_path, [(59.9, 10.7), (59.9, 10.7), (59.91, 10.71), ("", "")])
    out = tmp_path / "noise.csv"
    calls, sleeps = [], []

    def get(url, params, headers, timeout):
        calls.append(params["bbox"])
        return _Resp({"features": [_feature(65)]})

    assert fn.run(CFG, lp, out, None, get, sleeps.append) == (2, 0)
    assert len(calls) == 2 and sleeps == [1.0]         # duplicate + blank skipped
    assert fn.load_noise(out) == {("59.9000", "10.7000"): 65, ("59.9100", "10.7100"): 65}
    # second run: nothing new to fetch
    assert fn.run(CFG, lp, out, None, get, sleeps.append) == (0, 0)
    assert len(calls) == 2


def test_run_stops_after_repeated_failures(tmp_path):
    lp = _listings(tmp_path, [(59.9 + i / 100, 10.7) for i in range(5)])
    out = tmp_path / "noise.csv"
    calls = []

    def get(url, params, headers, timeout):
        calls.append(1)
        return _Resp(fail=True)

    assert fn.run(CFG, lp, out, None, get, lambda s: None) == (0, 2)
    assert len(calls) == 2 and not out.exists()


def test_main_missing_listings(tmp_path, capsys):
    assert fn.main(["--listings", str(tmp_path / "nope.csv")]) == 1
    assert "fetch_finn.py" in capsys.readouterr().err
