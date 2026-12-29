# Mexico Gas Prices API — CNE Gasolina & Diésel by Station (MCP-ready)

Get the **current price of gasolina regular (Magna), premium and diésel at every gas station in Mexico**, straight from the official **CNE (Comisión Nacional de Energía, formerly CRE)** open-data XML feeds. Search **near a point (latitude/longitude + radius, Haversine distance)**, by **state (entidad federativa)** or by **postal code**, filter by fuel and sort by **cheapest** or **nearest**.

Built for **fleet and logistics apps, price-comparison sites, fuel-card analytics, travel planners and AI agents (MCP)**. One or two input fields are enough; output is flat JSON. Pay only per station returned.

## Why this Actor

- **Official, public source only**: the two XML feeds CNE links from its price consultation page ([cne.gob.mx — Precios de gasolinas y diésel](https://www.cne.gob.mx/ConsultaPrecios/GasolinasyDiesel/GasolinasyDiesel.html)):
  - stations: `https://publicacionexterna.azurewebsites.net/publicaciones/places` (~15,000 permits)
  - prices: `https://publicacionexterna.azurewebsites.net/publicaciones/prices` (~13,800 stations with prices)
- **Updated daily at 18:00 (UTC-6)** by CNE. The Actor caches both feeds gzip-compressed for **6 hours** in the named Key-Value Store `mx-cne-fuel-cache` and revalidates with **ETag / Last-Modified** when the server sends them, so most runs never re-download the ~5 MB of XML.
- **Cheap to run**: plain HTTP (`httpx`) + `lxml`, no browser, **256 MB** of memory, parses the full country in well under a second.
- **Exact distances** with the Haversine formula (mean Earth radius 6,371.0088 km).
- **Clean data handling**: stations split across several `<place>` nodes are merged; when CNE publishes the same fuel twice for a station, the lowest price is kept; stations with no location (`x=0, y=0`) are excluded from geographic searches.
- **Timestamps in ISO 8601, Guadalajara / Central time** (`2026-12-08T18:00:00-06:00`).

## Pricing (Pay-Per-Event)

| Event | When it is charged | Price |
|---|---|---|
| `station-price` | Each gas station returned in the dataset | **$0.002** ($2.00 per 1,000 stations) |
| `apify-actor-start` | Once per run (synthetic) | Apify default |

Typical costs: 25 nearest/cheapest stations = **$0.05**; every station in a 5 km radius in Zapopan (~50) = **$0.10**. The Actor stops cleanly as soon as your maximum charge per run is reached (`event_charge_limit_reached`).

## Input

| Field | Type | Default | Description |
|---|---|---|---|
| `latitude` | number | – | Search center latitude (WGS84). Requires `longitude`. |
| `longitude` | number | – | Search center longitude (negative in Mexico). |
| `radiusKm` | number | `5` | Search radius in km (only with coordinates). |
| `state` | string | – | `Jalisco`, `CDMX`, `Nuevo León`, INEGI code `14` or ISO `JAL`. |
| `postalCode` | string | – | 5-digit código postal. **Resolves to its state** (see note). |
| `fuelType` | enum | `all` | `all`, `regular`, `premium`, `diesel`. |
| `sortBy` | enum | `price_asc` | `price_asc` (cheapest first) or `distance_asc` (nearest first). |
| `maxResults` | integer | `25` | Max stations returned (= max billable events). |
| `forceRefresh` | boolean | `false` | Bypass the 6 h cache. |

All fields are optional. With no location the Actor returns the cheapest stations nationwide.

**What the CNE feed does and does not contain.** The official XML has only: `place_id`, permit holder name, CRE/CNE permit (`cre_id`), coordinates and prices by fuel type. It has **no address, postal code, municipality, state, brand or timestamp**. Therefore:

- `state` is computed from each station's coordinates against INEGI state outlines (simplified; coastal points are snapped to the nearest state within ~15 km).
- `postalCode` is mapped to its **state** by its first two digits (SEPOMEX numbering) — it is *not* a neighborhood filter. For neighborhood-level searches, send `latitude`/`longitude` + `radiusKm`.
- `brand` is filled only when a known retail brand appears in the permit holder's name (e.g. `Costco Gas, S.A. de C.V.` → `Costco`); otherwise `null`.
- `updated_at` is the feed's `Last-Modified` header when present; otherwise the CNE 18:00 (UTC-6) daily publication the data belongs to.

### Example input (Zapopan, Jalisco — 5 km, cheapest regular first)

```json
{
  "latitude": 20.7214,
  "longitude": -103.3918,
  "radiusKm": 5,
  "fuelType": "regular",
  "maxResults": 10
}
```

## Output

One flat item per station:

```json
{
  "place_id": "10785",
  "cre_permit": "PL/9581/EXP/ES/2015",
  "station_name": "SERVICIO SAN MIGUEL DE MEZQUITAN S.A. DE C.V.",
  "brand": null,
  "latitude": 20.70011,
  "longitude": -103.3569,
  "distance_km": 4.334,
  "price_regular": 23.38,
  "price_premium": 28.29,
  "price_diesel": null,
  "currency": "MXN",
  "updated_at": "2026-12-08T18:00:00-06:00",
  "source_url": "https://publicacionexterna.azurewebsites.net/publicaciones/prices"
}
```

Prices are MXN per liter as reported by each permit holder to CNE. `distance_km` is `null` when no coordinates were sent.

## Use with AI agents (MCP)

Add the Apify MCP server to your MCP client (Claude Desktop, Cursor, VS Code…) with this Actor enabled:

```json
{
  "mcpServers": {
    "apify": {
      "command": "npx",
      "args": ["-y", "@apify/actors-mcp-server", "--actors", "mibaowlaw/mx-fuel-prices-cne"],
      "env": { "APIFY_TOKEN": "<YOUR_APIFY_TOKEN>" }
    }
  }
}
```

Or use the hosted server: `https://mcp.apify.com/?tools=mibaowlaw/mx-fuel-prices-cne`.

Example prompts: *"Cheapest diesel within 10 km of 25.6866, -100.3161"*, *"Nearest 5 gas stations to me in Zapopan and their premium price"*, *"Top 20 cheapest regular gasoline stations in Querétaro"*.

## API example

```bash
curl -X POST "https://api.apify.com/v2/acts/mibaowlaw~mx-fuel-prices-cne/run-sync-get-dataset-items?token=$APIFY_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"latitude":20.7214,"longitude":-103.3918,"radiusKm":5,"maxResults":5}'
```

## FAQ

**How fresh are the prices?** CNE republishes the feed every day at 18:00 Central time; the Actor serves data at most 6 hours older than the last download (use `forceRefresh` to force a new download).

**Is this personal data?** No. The feeds are public CNE open data about permitted fuel retail stations. Some permits are held by individuals; their name appears exactly as CNE publishes it.

**Keywords**: Mexico gas prices, precios gasolina México, CNE, CRE, gasolina Magna, Premium, diésel, gasolineras cerca de mí, Guadalajara, Zapopan, Monterrey, CDMX, fuel price API, MCP tool.
---

## More Mexico Public Data Actors (MCP-Ready)

All Actors in this suite run on lightweight HTTP (no browser overhead), return flat JSON with ISO 8601 timestamps (`UTC-6`), and support Pay-Per-Event pricing with `Limited permissions` for AI agents via `https://mcp.apify.com`.

| Actor | Official Source | Best For | Pricing (Free Tier) |
| :--- | :--- | :--- | :--- |
| **[Mexico SAT 69-B EFOS Blacklist Checker](https://apify.com/mibaowlaw/mx-sat-69b-checker)** | SAT (Art. 69-B CFF) | RFC compliance, KYC, supplier due diligence | `$5.00 / 1,000` checks |
| **[Mexico DOF Intelligence Scraper](https://apify.com/mibaowlaw/mx-dof-intelligence-scraper)** | Diario Oficial de la Federación | Daily regulatory monitoring & clean Markdown for RAG | `$10.00 / 1,000` documents |
| **[Mexico Gas Prices API (CNE)](https://apify.com/mibaowlaw/mx-fuel-prices-cne)** | CNE (ex-CRE) Open Data | Current Magna, Premium & Diesel prices by GPS radius or state | `$2.00 / 1,000` stations |
| **[Mexico Government Tenders API (ComprasMX)](https://apify.com/mibaowlaw/mx-comprasmx-tenders-scraper)** | ComprasMX Open Data | Federal *licitaciones públicas*, CUCoP codes & deadlines | `$15.00 / 1,000` tenders |
| **[Mexico Trademark Search API (IMPI)](https://apify.com/mibaowlaw/mx-impi-trademark-monitor)** | IMPI Marcanet 2.0 | Brand clearance, Nice class lookup & expiration tracking | `$20.00 / 1,000` records |
| **[Mexico B2B Leads API (INEGI DENUE)](https://apify.com/mibaowlaw/mx-inegi-denue-prospector)** | INEGI DENUE (5M+ businesses) | B2B prospecting by SCIAN activity, state or GPS radius | `$3.00 / 1,000` leads |
| **[Mexico Gas Prices API & MCP Server](https://apify.com/mibaowlaw/mexico-gas-prices-mcp-server-live-cne-fuel-prices-by-station)** | CNE + INEGI DENUE | Price trends, price changes, city rankings and station reports for AI agents | from `$0.01` per tool call |
| **[Home Depot Mexico Scraper & API](https://apify.com/mibaowlaw/home-depot-mexico-mcp-server-prices-stock-by-store-deals)** | homedepot.com.mx public catalog | Prices, promotions and stock by store | `$2.00 / 1,000` products |
