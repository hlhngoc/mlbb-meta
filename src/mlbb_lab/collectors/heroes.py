from mlbb_lab.collectors.base import Collector

SOURCE = "heroes"


def catalog_rows(payload: dict) -> list[dict]:
    if not isinstance(payload, dict):
        raise TypeError("MLBBDex response must be an object")
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows or payload.get("total") != len(rows):
        raise ValueError("Invalid or incomplete MLBBDex catalog")
    return rows


def collect_heroes(collector: Collector, url: str) -> None:
    catalog_rows(collector.fetch(url))
