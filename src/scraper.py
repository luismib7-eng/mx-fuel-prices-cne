"""Download, cache, parse and query the official CNE (ex-CRE) gas station XML feeds.

Verified sources (Dec 2026). Both URLs are the ones hard-coded in CNE's own download script
https://www.cne.gob.mx/ConsultaPrecios/GasolinasyDiesel/js/DescargaPreciosConsolidados.js
linked from https://www.cne.gob.mx/ConsultaPrecios/GasolinasyDiesel/GasolinasyDiesel.html
("Listado de Precios Comerciales de Gasolina y Diesel por Estación de Servicio (XML)",
updated daily at 18:00 GMT-6):

places  -> <places><place place_id="2039"><name/><cre_id/><location><x>lon</x><y>lat</y></location></place>...
           ~15,050 stations, UTF-8. A few dozen stations report x=0,y=0 (no location).
prices  -> <places><place place_id="11703"><gas_price type="regular|premium|diesel">22.95</gas_price>...</place>...
           ~13,800 stations. The same place_id can appear in several <place> nodes (one per product)
           and, rarely, the same fuel type twice with different prices (kept: the lowest).

Neither feed contains address, postal code, state, municipality, brand or a timestamp.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import math
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import httpx
from lxml import etree

from .models import ActorInput, FuelType, SortBy, StationPrice

log = logging.getLogger(__name__)

SOURCE_PAGE_URL = "https://www.cne.gob.mx/ConsultaPrecios/GasolinasyDiesel/GasolinasyDiesel.html"
PLACES_URL = "https://publicacionexterna.azurewebsites.net/publicaciones/places"
PRICES_URL = "https://publicacionexterna.azurewebsites.net/publicaciones/prices"

CACHE_STORE_NAME = "mx-cne-fuel-cache"  # Apify named KV store (lowercase/hyphens only)
CACHE_KEYS = {"places": "CNE_PLACES_XML_GZ", "prices": "CNE_PRICES_XML_GZ"}
CACHE_META_KEY = "CNE_CACHE_META"  # {"places": {fetched_at, etag, last_modified, bytes}, "prices": {...}}
CACHE_TTL_SECONDS = 6 * 3600

MX_TZ = timezone(timedelta(hours=-6), name="CST")  # Guadalajara / Mexico City (no DST since 2022)
PUBLISH_HOUR_MX = 18  # CNE: "Actualizado diariamente a las 18:00 hrs (GMT-6)"
EARTH_RADIUS_KM = 6371.0088  # IUGG mean Earth radius

DATA_DIR = Path(__file__).resolve().parent / "data"

# --------------------------------------------------------------------------- helpers


def now_mx() -> datetime:
    return datetime.now(MX_TZ).replace(microsecond=0)


def to_mx_iso(dt: datetime) -> str:
    return dt.astimezone(MX_TZ).replace(microsecond=0).isoformat()


def publication_slot(at: datetime) -> datetime:
    """Most recent daily 18:00 (UTC-6) CNE publication at or before `at`."""
    local = at.astimezone(MX_TZ)
    slot = local.replace(hour=PUBLISH_HOUR_MX, minute=0, second=0, microsecond=0)
    if slot > local:
        slot -= timedelta(days=1)
    return slot


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).upper()
    return re.sub(r"[^A-Z0-9]+", " ", text).strip()


# Brand is NOT in the CNE feed; we only flag well-known retail brands that appear in the permit holder's name.
_BRANDS: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(rf"\b{pat}\b"))
    for name, pat in [
        ("Costco", r"COSTCO"),
        ("Oxxo Gas", r"OXXO"),
        ("G500", r"G ?500"),
        ("Pemex", r"PEMEX"),
        ("BP", r"BP"),
        ("Shell", r"SHELL"),
        ("Mobil", r"MOBIL"),
        ("Chevron", r"CHEVRON"),
        ("Arco", r"ARCO"),
        ("TotalEnergies", r"TOTAL ?ENERGIES"),
        ("Repsol", r"REPSOL"),
        ("Hidrosina", r"HIDROSINA"),
        ("Petro Seven", r"PETRO ?(?:7|SEVEN)"),
        ("Gulf", r"GULF"),
        ("La Gas", r"LA GAS"),
        ("Rendichicas", r"RENDICHICAS"),
        ("Orsan", r"ORSAN"),
        ("FullGas", r"FULL ?GAS"),
        ("Valero", r"VALERO"),
        ("Akron", r"AKRON"),
    ]
]


def detect_brand(station_name: str) -> str | None:
    folded = _fold(station_name)
    for name, rx in _BRANDS:
        if rx.search(folded):
            return name
    return None


# --------------------------------------------------------------------------- states / postal codes

_STATE_ALIASES = {
    "CDMX": "09", "DF": "09", "DISTRITO FEDERAL": "09", "CIUDAD DE MEXICO": "09", "MEXICO CITY": "09",
    "ESTADO DE MEXICO": "15", "EDOMEX": "15", "EDO MEX": "15", "MEXICO": "15", "STATE OF MEXICO": "15",
    "COAHUILA": "05", "MICHOACAN": "16", "VERACRUZ": "30", "NUEVO LEON": "19", "QUERETARO": "22",
    "BC": "02", "BCS": "03", "NL": "19", "SLP": "24", "QROO": "23", "Q ROO": "23",
}
_STATE_ISO = {
    "AGU": "01", "BCN": "02", "BCS": "03", "CAM": "04", "COA": "05", "COL": "06", "CHP": "07", "CHH": "08",
    "CMX": "09", "DUR": "10", "GUA": "11", "GRO": "12", "HID": "13", "JAL": "14", "MEX": "15", "MIC": "16",
    "MOR": "17", "NAY": "18", "NLE": "19", "OAX": "20", "PUE": "21", "QUE": "22", "ROO": "23", "SLP": "24",
    "SIN": "25", "SON": "26", "TAB": "27", "TAM": "28", "TLA": "29", "VER": "30", "YUC": "31", "ZAC": "32",
}

# First two digits of the código postal (SEPOMEX) -> INEGI state code.
_CP_PREFIX: dict[int, str] = {}
for _code, _ranges in {
    "09": [(1, 16)], "01": [(20, 20)], "02": [(21, 22)], "03": [(23, 23)], "04": [(24, 24)], "05": [(25, 27)],
    "06": [(28, 28)], "07": [(29, 30)], "08": [(31, 33)], "10": [(34, 35)], "11": [(36, 38)], "12": [(39, 41)],
    "13": [(42, 43)], "14": [(44, 49)], "15": [(50, 57)], "16": [(58, 61)], "17": [(62, 62)], "18": [(63, 63)],
    "19": [(64, 67)], "20": [(68, 71)], "21": [(72, 75)], "22": [(76, 76)], "23": [(77, 77)], "24": [(78, 79)],
    "25": [(80, 82)], "26": [(83, 85)], "27": [(86, 86)], "28": [(87, 89)], "29": [(90, 90)], "30": [(91, 96)],
    "31": [(97, 97)], "32": [(98, 99)],
}.items():
    for _a, _b in _ranges:
        for _p in range(_a, _b + 1):
            _CP_PREFIX[_p] = _code


@lru_cache(maxsize=1)
def load_states() -> dict[str, dict[str, Any]]:
    """INEGI state code -> {"name", "polygons": [[ [lon, lat], ... ], ...], "bbox"} (simplified outlines)."""
    raw = json.loads((DATA_DIR / "mx_states.json").read_text(encoding="utf-8"))
    for st in raw.values():
        xs = [p[0] for ring in st["polygons"] for p in ring]
        ys = [p[1] for ring in st["polygons"] for p in ring]
        st["bbox"] = (min(xs), min(ys), max(xs), max(ys))
    return raw


def resolve_state(value: str) -> str | None:
    """Accepts a state name (accent/case-insensitive), INEGI code ('14') or ISO 3166-2 ('JAL', 'MX-JAL')."""
    states = load_states()
    v = value.strip()
    if v.isdigit() and f"{int(v):02d}" in states:
        return f"{int(v):02d}"
    folded = _fold(v)
    iso = folded.removeprefix("MX ").replace(" ", "")
    if iso in _STATE_ISO:
        return _STATE_ISO[iso]
    for code, st in states.items():
        if _fold(st["name"]) == folded:
            return code
    return _STATE_ALIASES.get(folded)


def state_from_postal_code(cp: str) -> str | None:
    if len(cp) != 5 or not cp.isdigit():
        return None
    return _CP_PREFIX.get(int(cp[:2]))


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _dist_to_ring_deg(lon: float, lat: float, ring: list[list[float]]) -> float:
    best = float("inf")
    for i in range(len(ring) - 1):
        x1, y1 = ring[i]
        x2, y2 = ring[i + 1]
        dx, dy = x2 - x1, y2 - y1
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((lon - x1) * dx + (lat - y1) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.hypot(lon - (x1 + t * dx), lat - (y1 + t * dy)))
    return best


def state_of_point(lat: float, lon: float, *, coast_tolerance_deg: float = 0.15) -> str | None:
    """INEGI code of the state containing the point; coastal points just outside the simplified outline
    are snapped to the nearest state within ~15 km."""
    states = load_states()
    for code, st in states.items():
        x0, y0, x1, y1 = st["bbox"]
        if x0 <= lon <= x1 and y0 <= lat <= y1 and any(_point_in_ring(lon, lat, r) for r in st["polygons"]):
            return code
    best_code, best_d = None, coast_tolerance_deg
    for code, st in states.items():
        x0, y0, x1, y1 = st["bbox"]
        if not (x0 - best_d <= lon <= x1 + best_d and y0 - best_d <= lat <= y1 + best_d):
            continue
        for r in st["polygons"]:
            d = _dist_to_ring_deg(lon, lat, r)
            if d < best_d:
                best_code, best_d = code, d
    return best_code


# --------------------------------------------------------------------------- parsing


@dataclass(slots=True)
class Station:
    place_id: str
    name: str
    cre_id: str | None
    lat: float | None
    lon: float | None
    regular: float | None = None
    premium: float | None = None
    diesel: float | None = None

    def price(self, fuel: FuelType) -> float | None:
        if fuel is FuelType.ALL:
            return next((p for p in (self.regular, self.premium, self.diesel) if p is not None), None)
        return getattr(self, fuel.value)

    @property
    def has_price(self) -> bool:
        return self.regular is not None or self.premium is not None or self.diesel is not None


def _xml_root(raw: bytes) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=True)
    root = etree.fromstring(raw.lstrip(), parser=parser)
    if root.tag != "places":
        raise ValueError(f"Unexpected CNE XML root <{root.tag}>; feed layout changed?")
    return root


def _float(text: str | None) -> float | None:
    try:
        v = float((text or "").strip())
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse_places(raw: bytes) -> dict[str, Station]:
    out: dict[str, Station] = {}
    for el in _xml_root(raw).iterfind("place"):
        pid = (el.get("place_id") or "").strip()
        if not pid:
            continue
        lon = _float(el.findtext("location/x"))
        lat = _float(el.findtext("location/y"))
        if lat is None or lon is None or (lat == 0 and lon == 0) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            lat = lon = None
        out[pid] = Station(
            place_id=pid,
            name=re.sub(r"\s+", " ", el.findtext("name") or "").strip(),
            cre_id=(el.findtext("cre_id") or "").strip() or None,
            lat=lat,
            lon=lon,
        )
    if not out:
        raise ValueError("CNE places XML contained no <place> nodes")
    return out


def parse_prices(raw: bytes) -> dict[str, dict[str, float]]:
    """place_id -> {"regular": 23.99, ...}; duplicated fuel types keep the lowest positive price."""
    out: dict[str, dict[str, float]] = {}
    for el in _xml_root(raw).iterfind("place"):
        pid = (el.get("place_id") or "").strip()
        if not pid:
            continue
        for gp in el.iterfind("gas_price"):
            fuel = (gp.get("type") or "").strip().lower()
            val = _float(gp.text)
            if fuel not in ("regular", "premium", "diesel") or val is None or val <= 0:
                continue
            slot = out.setdefault(pid, {})
            if fuel not in slot or val < slot[fuel]:
                slot[fuel] = val
    return out


def merge(places: dict[str, Station], prices: dict[str, dict[str, float]]) -> list[Station]:
    """Stations that report at least one price (prices for unknown place_ids are dropped)."""
    merged: list[Station] = []
    for pid, pr in prices.items():
        st = places.get(pid)
        if st is None:
            continue
        st.regular, st.premium, st.diesel = pr.get("regular"), pr.get("premium"), pr.get("diesel")
        if st.has_price:
            merged.append(st)
    return merged


# --------------------------------------------------------------------------- download + cache


class KVStoreLike(Protocol):
    async def get_value(self, key: str, default_value: Any = None) -> Any: ...
    async def set_value(self, key: str, value: Any, content_type: str | None = None) -> None: ...


async def download(
    client: httpx.AsyncClient,
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    retries: int = 4,
    base_delay: float = 1.5,
) -> tuple[bytes | None, dict[str, str]]:
    """GET with exponential backoff; conditional when validators are known. (None, headers) on 304."""
    headers: dict[str, str] = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 304:
                return None, {k.lower(): v for k, v in resp.headers.items()}
            if resp.status_code in (408, 429, 500, 502, 503, 504):
                raise httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
            resp.raise_for_status()
            body = resp.content
            if b"<places" not in body[:500]:
                raise httpx.HTTPStatusError("Response is not the CNE XML feed", request=resp.request, response=resp)
            return body, {k.lower(): v for k, v in resp.headers.items()}
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_exc = exc
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            if status is not None and 400 <= status < 500 and status not in (408, 429):
                raise
            delay = base_delay * (2**attempt)
            log.warning("CNE download %s failed (%s), retry %d/%d in %.1fs", url, exc, attempt + 1, retries, delay)
            await asyncio.sleep(delay)
    raise RuntimeError(f"Could not download {url} after {retries} attempts: {last_exc}")


async def _load_one(
    kind: str,
    url: str,
    store: KVStoreLike | None,
    client: httpx.AsyncClient,
    meta: dict[str, Any],
    *,
    force_refresh: bool,
    ttl_seconds: int,
) -> tuple[bytes, str, dict[str, Any]]:
    m: dict[str, Any] = dict(meta.get(kind) or {})
    cached: bytes | None = None
    if store is not None:
        blob = await store.get_value(CACHE_KEYS[kind])
        if blob:
            try:
                cached = gzip.decompress(blob)
            except (OSError, TypeError):
                cached = None
    age = time.time() - float(m.get("fetched_at", 0))
    if cached and not force_refresh and age < ttl_seconds:
        log.info("Using cached CNE %s XML (age %.0f min)", kind, age / 60)
        return cached, "cache", m

    raw, headers = await download(
        client,
        url,
        etag=m.get("etag") if cached else None,
        last_modified=m.get("last_modified") if cached else None,
    )
    origin = "download"
    if raw is None:  # 304 Not Modified
        raw, origin = cached, "revalidated"
    assert raw is not None
    if store is not None and origin == "download":
        await store.set_value(CACHE_KEYS[kind], gzip.compress(raw, 6), content_type="application/gzip")
    m = {
        "fetched_at": time.time(),
        "etag": headers.get("etag") or m.get("etag"),
        "last_modified": headers.get("last-modified") or m.get("last_modified"),
        "bytes": len(raw),
    }
    return raw, origin, m


async def load_feeds(
    store: KVStoreLike | None,
    client: httpx.AsyncClient,
    *,
    force_refresh: bool = False,
    ttl_seconds: int = CACHE_TTL_SECONDS,
) -> tuple[bytes, bytes, dict[str, Any], dict[str, str]]:
    """Return (places_xml, prices_xml, meta, origins). Downloads both feeds concurrently when stale."""
    meta: dict[str, Any] = (await store.get_value(CACHE_META_KEY) or {}) if store is not None else {}
    (places, o1, m1), (prices, o2, m2) = await asyncio.gather(
        _load_one("places", PLACES_URL, store, client, meta, force_refresh=force_refresh, ttl_seconds=ttl_seconds),
        _load_one("prices", PRICES_URL, store, client, meta, force_refresh=force_refresh, ttl_seconds=ttl_seconds),
    )
    new_meta = {"places": m1, "prices": m2}
    if store is not None and new_meta != meta:
        await store.set_value(CACHE_META_KEY, new_meta)
    return places, prices, new_meta, {"places": o1, "prices": o2}


def data_updated_at(prices_meta: dict[str, Any]) -> str:
    """Last-Modified of the prices feed when the server sends it, else the 18:00 (UTC-6) publication slot
    in effect when the feed was fetched."""
    lm = prices_meta.get("last_modified")
    if lm:
        try:
            return to_mx_iso(parsedate_to_datetime(lm))
        except (TypeError, ValueError):
            pass
    fetched = datetime.fromtimestamp(float(prices_meta.get("fetched_at") or time.time()), tz=timezone.utc)
    return to_mx_iso(publication_slot(fetched))


# --------------------------------------------------------------------------- query


def query_stations(stations: list[Station], cfg: ActorInput, *, updated_at: str) -> list[StationPrice]:
    state_code: str | None = None
    if cfg.state:
        state_code = resolve_state(cfg.state)
        if state_code is None:
            raise ValueError(f"Unknown Mexican state '{cfg.state}'. Use a name ('Jalisco'), INEGI code ('14') or ISO code ('JAL').")
    elif cfg.postal_code:
        state_code = state_from_postal_code(cfg.postal_code)
        if state_code is None:
            raise ValueError(f"Postal code '{cfg.postal_code}' does not map to any Mexican state.")

    rows: list[tuple[Station, float | None]] = []
    for st in stations:
        if cfg.fuel_type is not FuelType.ALL and st.price(cfg.fuel_type) is None:
            continue
        dist: float | None = None
        if cfg.has_coords:
            if st.lat is None or st.lon is None:
                continue
            # cheap bounding-box reject before the exact Haversine
            if abs(st.lat - cfg.latitude) > cfg.radius_km / 110.0 + 0.01:  # type: ignore[operator]
                continue
            dist = haversine_km(cfg.latitude, cfg.longitude, st.lat, st.lon)  # type: ignore[arg-type]
            if dist > cfg.radius_km:
                continue
        if state_code is not None:
            if st.lat is None or st.lon is None or state_of_point(st.lat, st.lon) != state_code:
                continue
        rows.append((st, dist))

    inf = float("inf")
    if cfg.sort_by is SortBy.DISTANCE_ASC and cfg.has_coords:
        rows.sort(key=lambda r: (r[1] if r[1] is not None else inf, r[0].price(cfg.fuel_type) or inf))
    else:
        rows.sort(key=lambda r: (r[0].price(cfg.fuel_type) or inf, r[1] if r[1] is not None else inf, r[0].place_id))

    return [
        StationPrice(
            place_id=st.place_id,
            cre_permit=st.cre_id,
            station_name=st.name,
            brand=detect_brand(st.name),
            latitude=st.lat,
            longitude=st.lon,
            distance_km=round(d, 3) if d is not None else None,
            price_regular=st.regular,
            price_premium=st.premium,
            price_diesel=st.diesel,
            currency="MXN",
            updated_at=updated_at,
            source_url=PRICES_URL,
        )
        for st, d in rows[: cfg.max_results]
    ]


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(90.0, connect=15.0),
        follow_redirects=True,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; mx-fuel-prices-cne/1.0; +https://apify.com)",
            "Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip, deflate",
        },
    )
