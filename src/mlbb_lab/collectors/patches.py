import re
from datetime import date
from urllib.parse import quote

from mlbb_lab.collectors.base import Collector

SOURCE = "patches"


def patch_calendar(payload: dict) -> list[dict]:
    entries = payload["data"]
    if not entries or len(entries) != payload["total"]:
        raise ValueError("Incomplete MLBBDex patch index")
    rows = []
    for entry in entries:
        if entry.get("date") and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+[a-z]?", entry["version"]):
            server = (
                "advance"
                if re.search(r"advanced? server", entry["title"], re.IGNORECASE)
                else "original"
            )
            rows.append(
                {
                    "version": entry["version"],
                    "server": server,
                    "release_date": date.fromisoformat(entry["date"]),
                }
            )
    if not rows:
        raise ValueError("No dated MLBBDex patches")
    return rows


def collect_patches(collector: Collector, url: str) -> None:
    patches = patch_calendar(collector.fetch(url))
    originals = sorted(
        (p for p in patches if p["server"] == "original"),
        key=lambda p: p["release_date"],
        reverse=True,
    )
    versions = list(dict.fromkeys(row["version"] for row in originals))[:3]
    for version in versions:
        detail = collector.fetch(f"{url.rstrip('/')}/{quote(version)}")["data"]
        if detail["version"] != version or "adjustments" not in detail:
            raise ValueError(f"Unexpected detail for original patch {version}")
        if re.search(r"advanced? server", detail["title"], re.IGNORECASE):
            raise ValueError(f"Detail for {version} belongs to the advance server")
