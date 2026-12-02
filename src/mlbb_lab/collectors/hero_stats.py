from itertools import product

from mlbb_lab.collectors.base import Collector

RANKS = ("all", "epic", "legend", "mythic", "honor", "glory")
WINDOWS = (1, 7)
SOURCE = "hero_stats"


def records_page(payload: dict) -> tuple[list[dict], int]:
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise ValueError("Rone Arena returned an unsuccessful response")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TypeError("Rone Arena response lacks data")
    records, total = data.get("records"), data.get("total")
    if not isinstance(records, list) or not records or type(total) is not int:
        raise ValueError("Rone Arena response lacks records or a valid total")
    if total < len(records):
        raise ValueError("Rone Arena record count exceeds total")
    return records, total


def collect_hero_stats(collector: Collector, url: str) -> None:
    for rank, days in product(RANKS, WINDOWS):
        page = 1
        seen: set[int] = set()
        expected = None
        while True:
            records, total = records_page(
                collector.fetch(
                    url,
                    {
                        "rank": rank,
                        "days": days,
                        "lang": "en",
                        "index": page,
                        "size": 200,
                        "sort_field": "win_rate",
                        "sort_order": "desc",
                    },
                )
            )
            if expected is None:
                expected = total
            hero_ids = {record["data"]["main_heroid"] for record in records}
            if total != expected or len(hero_ids) != len(records) or hero_ids & seen:
                raise ValueError(f"Inconsistent Rone Arena pagination for {rank}/{days}")
            seen.update(hero_ids)
            if len(seen) >= total:
                if len(seen) != total:
                    raise ValueError(f"Unexpected Rone Arena total for {rank}/{days}")
                break
            page += 1
