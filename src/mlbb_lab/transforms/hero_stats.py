from datetime import date
from decimal import Decimal
from itertools import product
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from mlbb_lab.collectors.hero_stats import RANKS, SOURCE, WINDOWS, records_page
from mlbb_lab.transforms.heroes import name_key


class RankRecord(BaseModel):
    main_heroid: int = Field(gt=0)
    main_hero_appearance_rate: Decimal = Field(ge=0, le=1)
    main_hero_win_rate: Decimal = Field(ge=0, le=1)
    main_hero_ban_rate: Decimal = Field(ge=0, le=1)


def rate_rows(payload: dict, url: str) -> list[dict]:
    query = parse_qs(urlsplit(url).query)
    rank = query["rank"][0]
    window = int(query["days"][0])
    if rank not in RANKS or window not in WINDOWS:
        raise ValueError(f"Unexpected rank/window: {rank}/{window}")
    records, _ = records_page(payload)
    rows = []
    for record in records:
        data = record["data"]
        values = RankRecord.model_validate(data)
        name = data["main_hero"]["data"]["name"]
        if not isinstance(name, str) or not name_key(name):
            raise ValueError("Missing Rone Arena hero name")
        rows.append(
            {
                "name": name,
                "rank_tier": rank,
                "window_days": window,
                "win_rate": values.main_hero_win_rate * 100,
                "pick_rate": values.main_hero_appearance_rate * 100,
                "ban_rate": values.main_hero_ban_rate * 100,
            }
        )
    return rows


def transform_hero_stats(engine: Engine, day: date) -> int:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1147, :day)"), {"day": day.toordinal()})
        snapshots = conn.execute(
            text("""
            SELECT s.snapshot_id, s.url, s.payload_json FROM raw.snapshots s
            JOIN raw.snapshot_observations o USING (snapshot_id)
            WHERE s.source = :source AND o.run_id = (
                SELECT max(run_id) FROM raw.ingestion_runs
                WHERE job = :source AND status = 'success'
                  AND CAST(started_at AT TIME ZONE 'Asia/Ho_Chi_Minh' AS date) = :day
            )
        """),
            {"source": SOURCE, "day": day},
        ).all()
        if not snapshots:
            raise ValueError(f"No successful Rone Arena collection for {day}")
        hero_ids: dict[str, int] = {}
        for hero in conn.execute(text("SELECT hero_id, slug, name FROM core.heroes")):
            for key in {name_key(hero.name), name_key(hero.slug)}:
                if key in hero_ids and hero_ids[key] != hero.hero_id:
                    raise ValueError(f"Ambiguous hero catalog name: {key}")
                hero_ids[key] = hero.hero_id
        patch_id = conn.execute(
            text("""
            SELECT patch_id FROM core.v_patch_calendar
            WHERE release_date <= :day AND (end_date IS NULL OR end_date >= :day)
            ORDER BY release_date DESC, patch_id DESC LIMIT 1
        """),
            {"day": day},
        ).scalar_one_or_none()

        rows = []
        seen = set()
        groups = set()
        for snapshot in snapshots:
            for row in rate_rows(snapshot.payload_json, snapshot.url):
                name = row.pop("name")
                hero_id = hero_ids.get(name_key(name))
                if hero_id is None:
                    raise ValueError(f"Unknown hero: {name}. Refresh the MLBBDex catalog")
                group = (row["rank_tier"], row["window_days"])
                stat_key = (hero_id, *group)
                if stat_key in seen:
                    raise ValueError(f"Duplicate hero stat: {name} {group}")
                seen.add(stat_key)
                groups.add(group)
                rows.append(
                    {
                        **row,
                        "snapshot_date": day,
                        "hero_id": hero_id,
                        "source": SOURCE,
                        "snapshot_id": snapshot.snapshot_id,
                        "patch_id": patch_id,
                    }
                )
        if groups != set(product(RANKS, WINDOWS)):
            raise ValueError("Rone Arena collection does not cover all expected rank/window pairs")
        conn.execute(
            text("""
            DELETE FROM core.hero_stats_daily WHERE snapshot_date = :day AND source = :source
        """),
            {"day": day, "source": SOURCE},
        )
        conn.execute(
            text("""
            INSERT INTO core.hero_stats_daily
                (snapshot_date, hero_id, rank_tier, window_days, win_rate, pick_rate, ban_rate,
                 source, snapshot_id, patch_id)
            VALUES (:snapshot_date, :hero_id, :rank_tier, :window_days, :win_rate, :pick_rate,
                    :ban_rate, :source, :snapshot_id, :patch_id)
        """),
            rows,
        )
    return len(rows)
