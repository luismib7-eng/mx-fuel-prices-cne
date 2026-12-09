"""Offline tests use a real excerpt of the CNE places/prices XML (captured 2026-12-09): every station within
6 km of Zapopan (20.7214, -103.3918) plus Tijuana, CDMX, Aguascalientes, Guerrero and x=0/y=0 cases.
Live tests (`pytest -m live`) download the full feeds."""

from __future__ import annotations

import gzip
import time
from pathlib import Path

import httpx
import pytest

from src.models import ActorInput
from src.scraper import (
    CACHE_KEYS,
    CACHE_META_KEY,
    PLACES_URL,
    PRICES_URL,
    data_updated_at,
    detect_brand,
    haversine_km,
    load_feeds,
    merge,
    parse_places,
    parse_prices,
    publication_slot,
    query_stations,
    resolve_state,
    state_from_postal_code,
    state_of_point,
)

FIX = Path(__file__).parent / "fixtures"
PLACES_XML = (FIX / "places_sample.xml").read_bytes()
PRICES_XML = (FIX / "prices_sample.xml").read_bytes()
ZAPOPAN = {"latitude": 20.7214, "longitude": -103.3918, "radiusKm": 5}
UPDATED = "2026-12-08T18:00:00-06:00"


def stations():
    return merge(parse_places(PLACES_XML), parse_prices(PRICES_XML))


def run(**kw):
    return query_stations(stations(), ActorInput.model_validate(kw), updated_at=UPDATED)


# --------------------------------------------------------------------------- parsing


def test_parse_places_structure():
    places = parse_places(PLACES_XML)
    assert len(places) == 83
    p = places["3648"]
    assert p.name == "SERVICIO PATRIA S.A. DE C.V."
    assert p.cre_id == "PL/1725/EXP/ES/2015"
    assert (p.lat, p.lon) == (20.71266, -103.382)  # <y> is latitude, <x> longitude
    assert places["2044"].name == "ESTACIÓN RAEL S. DE R. L. DE C. V."  # UTF-8 accents
    assert places["13014"].lat is None and places["13014"].lon is None  # x=0,y=0 -> no location


def test_parse_prices_merges_split_nodes_and_keeps_lowest_duplicate():
    prices = parse_prices(PRICES_XML)
    assert prices["3290"] == {"regular": 23.99, "premium": 29.49, "diesel": 26.99}  # 3 separate <place> nodes
    assert prices["4941"] == {"diesel": 26.99, "regular": 23.99, "premium": 28.99}
    assert prices["9799"]["diesel"] == 26.99  # 27.45 and 26.99 published -> lowest
    assert prices["9453"]["diesel"] == 21.02
    assert prices["2993"] == {"regular": 23.39}


def test_merge_drops_stations_without_prices():
    st = {s.place_id: s for s in stations()}
    for pid in ("3648", "15733", "3215", "22280", "21471", "13014", "21181"):
        assert pid not in st
    assert st["29415"].regular == 23.69 and st["29415"].premium == 27.99 and st["29415"].diesel is None


# --------------------------------------------------------------------------- geo


def test_haversine():
    assert haversine_km(20.0, -103.0, 21.0, -103.0) == pytest.approx(111.195, abs=0.01)
    assert haversine_km(20.7214, -103.3918, 20.7214, -103.3918) == 0
    # Guadalajara cathedral -> CDMX Zócalo ~ 461 km
    assert haversine_km(20.6767, -103.3475, 19.4326, -99.1332) == pytest.approx(461, abs=5)


def test_zapopan_radius_5km_all_priced_stations():
    res = run(**ZAPOPAN, maxResults=500)
    assert len(res) == 50  # verified in-browser against the full feed: 55 stations within 5 km, 50 with prices
    assert all(r.distance_km is not None and r.distance_km <= 5 for r in res)
    assert all(r.currency == "MXN" and r.updated_at == UPDATED and r.source_url == PRICES_URL for r in res)
    regs = [r.price_regular for r in res if r.price_regular is not None]
    assert regs == sorted(regs)
    assert res[0].price_regular == 23.38 and res[0].place_id == "10785"


def test_default_max_results_and_distance_sort():
    res = run(**ZAPOPAN, sortBy="distance_asc")
    assert len(res) == 25
    d = [r.distance_km for r in res]
    assert d == sorted(d)
    assert res[0].place_id == "8566"  # GASOLINERIA SERVICIO ZAPOPAN, ~0.5 km
    assert res[0].distance_km == pytest.approx(haversine_km(20.7214, -103.3918, 20.71969, -103.3877), abs=0.001)


def test_fuel_type_filter():
    res = run(**ZAPOPAN, fuelType="diesel", maxResults=500)
    assert res and all(r.price_diesel is not None for r in res)
    assert [r.price_diesel for r in res] == sorted(r.price_diesel for r in res)
    prem = run(**ZAPOPAN, fuelType="premium", maxResults=1)
    assert prem[0].price_premium == 27.99 and prem[0].brand == "Costco"


def test_output_is_flat_and_exact_fields():
    item = run(**ZAPOPAN, maxResults=1)[0].model_dump(mode="json")
    assert list(item) == [
        "place_id", "cre_permit", "station_name", "brand", "latitude", "longitude", "distance_km",
        "price_regular", "price_premium", "price_diesel", "currency", "updated_at", "source_url",
    ]
    assert all(not isinstance(v, (dict, list)) for v in item.values())


# --------------------------------------------------------------------------- states / postal codes


def test_state_resolution():
    assert resolve_state("Jalisco") == resolve_state("jalisco") == resolve_state("14") == resolve_state("JAL") == "14"
    assert resolve_state("MX-JAL") == "14"
    assert resolve_state("CDMX") == resolve_state("Ciudad de Mexico") == resolve_state("Distrito Federal") == "09"
    assert resolve_state("Nuevo León") == resolve_state("nuevo leon") == "19"
    assert resolve_state("Estado de México") == "15"
    assert resolve_state("Atlantis") is None


def test_postal_code_prefix():
    assert state_from_postal_code("45116") == "14"  # Zapopan
    assert state_from_postal_code("06700") == "09"  # CDMX Roma Norte
    assert state_from_postal_code("22000") == "02"  # Tijuana
    assert state_from_postal_code("20000") == "01"  # Aguascalientes
    assert state_from_postal_code("00000") is None


def test_state_of_point_on_real_stations():
    assert state_of_point(20.71969, -103.3877) == "14"
    assert state_of_point(19.44769, -99.11136) == "09"
    assert state_of_point(32.47641, -116.9214) == "02"
    assert state_of_point(21.84588, -102.2814) == "01"
    assert state_of_point(16.69299, -98.41936) == "12"  # Ometepec, Guerrero


def test_state_and_postal_code_filters():
    jal = run(state="Jalisco", maxResults=500)
    gdl = [x for x in stations() if x.lon is not None and -103.5 < x.lon < -103.3]  # Guadalajara metro excerpt
    assert len(jal) == len(gdl) == 65 and all(20.6 < r.latitude < 20.8 for r in jal)
    cdmx = run(postalCode="06700", maxResults=500)
    assert {r.place_id for r in cdmx} == {"2993", "3076", "3123", "3367"}
    assert all(r.distance_km is None for r in cdmx)
    bc = run(state="BCN")
    assert {r.place_id for r in bc} == {"2039", "2044"}
    assert len(run(state="Jalisco", **{**ZAPOPAN, "radiusKm": 1}, maxResults=500)) == 4  # filters combine
    with pytest.raises(ValueError):
        run(state="Atlantis")


def test_national_query_without_location():
    res = run(fuelType="diesel", maxResults=3)
    assert [r.price_diesel for r in res] == [21.02, 25.39, 26.94]


def test_input_validation():
    with pytest.raises(Exception):
        ActorInput.model_validate({"latitude": 20.7})
    with pytest.raises(Exception):
        ActorInput.model_validate({"postalCode": "451"})
    cfg = ActorInput.model_validate({"postalCode": " 45 116 ", "state": ""})
    assert cfg.postal_code == "45116" and cfg.state is None and cfg.max_results == 25


# --------------------------------------------------------------------------- time / brand


def test_publication_slot_and_updated_at():
    from datetime import datetime
    from src.scraper import MX_TZ

    assert publication_slot(datetime(2026, 12, 9, 13, 0, tzinfo=MX_TZ)).isoformat() == "2026-12-08T18:00:00-06:00"
    assert publication_slot(datetime(2026, 12, 9, 18, 30, tzinfo=MX_TZ)).isoformat() == "2026-12-09T18:00:00-06:00"
    assert data_updated_at({"last_modified": "Wed, 09 Dec 2026 00:05:00 GMT"}) == "2026-12-08T18:05:00-06:00"
    ts = datetime(2026, 12, 9, 19, 9, tzinfo=MX_TZ).timestamp()
    assert data_updated_at({"fetched_at": ts}) == "2026-12-09T18:00:00-06:00"


def test_brand_detection_is_conservative():
    assert detect_brand("Costco Gas, S.A. de C.V.") == "Costco"
    assert detect_brand("SERVICIO PATRIA S.A. DE C.V.") is None
    assert detect_brand("ABC FUEL SERVICES S. DE R. L. DE C. V.") is None


# --------------------------------------------------------------------------- cache (KV store + ETag)


class FakeStore:
    def __init__(self):
        self.data = {}

    async def get_value(self, key, default_value=None):
        return self.data.get(key, default_value)

    async def set_value(self, key, value, content_type=None):
        self.data[key] = value


def mock_client(calls, *, etag='"v1"', not_modified=False):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), request.headers.get("if-none-match")))
        if not_modified and request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        body = PLACES_XML if str(request.url) == PLACES_URL else PRICES_XML
        return httpx.Response(200, content=body, headers={"ETag": etag})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_cache_download_then_hit_then_etag_revalidation():
    store, calls = FakeStore(), []
    async with mock_client(calls, not_modified=True) as c:
        pl, pr, meta, origins = await load_feeds(store, c)
        assert origins == {"places": "download", "prices": "download"} and pl == PLACES_XML and pr == PRICES_XML
        assert gzip.decompress(store.data[CACHE_KEYS["places"]]) == PLACES_XML
        assert store.data[CACHE_META_KEY]["prices"]["etag"] == '"v1"'

        _, _, _, origins = await load_feeds(store, c)
        assert origins == {"places": "cache", "prices": "cache"} and len(calls) == 2

        for k in ("places", "prices"):
            store.data[CACHE_META_KEY][k]["fetched_at"] = time.time() - 7 * 3600  # older than 6 h TTL
        _, pr2, _, origins = await load_feeds(store, c)
        assert origins == {"places": "revalidated", "prices": "revalidated"} and pr2 == PRICES_XML
        assert calls[-1][1] == '"v1"'

        _, _, _, origins = await load_feeds(store, c, force_refresh=True)
        assert set(origins.values()) <= {"download", "revalidated"} and len(calls) == 6


async def test_download_retries_then_succeeds(monkeypatch):
    import src.scraper as s

    async def no_sleep(_):
        return None

    monkeypatch.setattr(s.asyncio, "sleep", no_sleep)
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=PRICES_XML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        body, _ = await s.download(c, PRICES_URL)
    assert body == PRICES_XML and attempts["n"] == 3


# --------------------------------------------------------------------------- live


@pytest.mark.live
async def test_live_full_feeds_and_zapopan():
    from src.scraper import make_client

    async with make_client() as c:
        pl, pr, meta, origins = await load_feeds(None, c, force_refresh=True)
    print("\nLIVE meta:", meta)
    places, prices = parse_places(pl), parse_prices(pr)
    assert len(places) > 10_000 and len(prices) > 10_000
    st = merge(places, prices)
    res = query_stations(st, ActorInput.model_validate({**ZAPOPAN, "maxResults": 500}), updated_at=data_updated_at(meta["prices"]))
    print("LIVE Zapopan 5 km:", len(res), "stations; cheapest:", res[0].model_dump() if res else None)
    assert len(res) >= 30
    assert all(r.distance_km <= 5 for r in res)
    assert all(15 < (r.price_regular or 20) < 40 for r in res)
    assert res[0].updated_at.endswith("-06:00")


@pytest.mark.live
async def test_live_headers_report():
    """Prints which cache validators the CNE server actually sends (ETag / Last-Modified)."""
    from src.scraper import make_client

    async with make_client() as c:
        r = await c.head(PRICES_URL)
        if r.status_code >= 400:
            r = await c.get(PRICES_URL)
    print("\nLIVE prices headers:", dict(r.headers))
    assert r.status_code == 200
