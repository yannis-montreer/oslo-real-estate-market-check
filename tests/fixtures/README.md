# Test fixtures

Synthetic, made-up data used by the tests so they run on a fresh clone
without downloaded data. They are **not** real market data, and
`finn_listings.csv` contains no real listings. The real data is downloaded
into `data/` by `scripts/fetch_data.py` and `scripts/fetch_finn.py` and is
never committed.
