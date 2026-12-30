"""Apify orchestrator: input -> cached CNE XML feeds -> filtered stations charged per `station-price` event."""

from __future__ import annotations

from apify import Actor
from pydantic import ValidationError

from .models import ActorInput
from .scraper import (
    CACHE_STORE_NAME,
    data_updated_at,
    load_feeds,
    make_client,
    merge,
    parse_places,
    parse_prices,
    query_stations,
)

EVENT_NAME = "station-price"


async def main() -> None:
    async with Actor:
        try:
            cfg = ActorInput.model_validate(await Actor.get_input() or {})
        except ValidationError as exc:
            await Actor.fail(status_message=f"Invalid input: {exc.errors()[0]['msg']}")
            return
        if not (cfg.has_coords or cfg.state or cfg.postal_code):
            Actor.log.info("No location given: returning the cheapest stations nationwide.")

        store = await Actor.open_key_value_store(name=CACHE_STORE_NAME)
        async with make_client() as client:
            places_raw, prices_raw, meta, origins = await load_feeds(store, client, force_refresh=cfg.force_refresh)
        stations = merge(parse_places(places_raw), parse_prices(prices_raw))
        Actor.log.info("CNE feeds loaded (places: %s, prices: %s): %d priced stations", origins["places"], origins["prices"], len(stations))

        try:
            results = query_stations(stations, cfg, updated_at=data_updated_at(meta["prices"]))
        except ValueError as exc:
            await Actor.fail(status_message=str(exc))
            return

        pushed = 0
        for item in results:
            charge = await Actor.push_data(item.model_dump(mode="json"), charged_event_name=EVENT_NAME)
            pushed += 1
            if charge is not None and charge.event_charge_limit_reached:
                Actor.log.info("Max charge limit reached after %d stations; stopping cleanly.", pushed)
                await Actor.set_status_message(f"Stopped at charge limit after {pushed} stations.", is_terminal=True)
                break
        else:
            await Actor.set_status_message(f"Done: {pushed} stations returned ({len(stations)} priced stations in CNE feed).", is_terminal=True)
