import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from mlbb_lab.collectors.base import Collector
from mlbb_lab.collectors.hero_stats import collect_hero_stats
from mlbb_lab.collectors.heroes import collect_heroes
from mlbb_lab.db.engine import make_engine
from mlbb_lab.modules.m1_shrinkage import run_m1
from mlbb_lab.quality.checks import check_stats
from mlbb_lab.settings import Settings
from mlbb_lab.transforms.hero_stats import transform_hero_stats
from mlbb_lab.transforms.heroes import transform_heroes


@pytest.fixture
def warehouse(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to an empty disposable PostgreSQL database")
    monkeypatch.setenv("DATABASE_URL", url)
    settings = Settings()
    engine = make_engine(settings)
    config = Config("alembic.ini")
    with engine.connect() as conn:
        schemas = conn.execute(
            text("""
            SELECT schema_name FROM information_schema.schemata
            WHERE schema_name IN ('raw', 'core', 'analytics')
        """)
        ).all()
        assert not schemas, "Use a disposable database without existing warehouse schemas"
    with engine.connect() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")
    try:
        yield engine, settings
    finally:
        try:
            with engine.connect() as conn:
                config.attributes["connection"] = conn
                command.downgrade(config, "base")
        finally:
            engine.dispose()


def test_pipeline(warehouse, payload, monkeypatch):
    monkeypatch.setattr("mlbb_lab.collectors.base.sleep", lambda _: None)
    engine, settings = warehouse
    day = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    previous = day - timedelta(days=1)

    def respond(request):
        name = "mlbbdex" if request.url.path == "/heroes" else "rone_rank"
        return httpx.Response(200, json=payload(name))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with Collector(engine, client, "heroes", 2) as catalog:
            collect_heroes(catalog, "https://example.test/heroes")
        assert transform_heroes(engine) == 2
        assert transform_heroes(engine) == 2
        with Collector(engine, client, "hero_stats", 2) as stats:
            collect_hero_stats(stats, "https://example.test/rank")
        with engine.begin() as conn:
            conn.execute(
                text("""
                UPDATE raw.ingestion_runs SET started_at = started_at - INTERVAL '1 day'
                WHERE run_id = :run_id
            """),
                {"run_id": stats.run_id},
            )
            conn.execute(
                text("""
                INSERT INTO core.patches(version, server, release_date)
                VALUES ('test-original', 'original', :day), ('test-advance', 'advance', :day)
            """),
                {"day": day},
            )
        with Collector(engine, client, "hero_stats", 2) as repeat:
            collect_hero_stats(repeat, "https://example.test/rank")
        assert repeat.written == 0
        with pytest.raises(RuntimeError), Collector(engine, client, "hero_stats", 2) as incomplete:
            incomplete.fetch("https://example.test/rank", {"rank": "all", "days": 1})
            raise RuntimeError("interrupted collection")
    assert transform_hero_stats(engine, previous) == 24
    assert transform_hero_stats(engine, day) == 24
    assert transform_hero_stats(engine, day) == 24
    assert check_stats(engine, day, settings)
    assert run_m1(engine, day) == 72
    assert run_m1(engine, day) == 72
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM core.hero_stats_daily")).scalar_one() == 48
        assert (
            conn.execute(text("SELECT count(*) FROM analytics.hero_wr_shrunk")).scalar_one() == 72
        )
        assert conn.execute(text("SELECT count(*) FROM analytics.v_meta_now")).scalar_one() == 2
        assert (
            conn.execute(text("SELECT count(*) FROM raw.snapshot_observations")).scalar_one() == 26
        )
        assert (
            conn.execute(
                text("""
            SELECT status FROM raw.ingestion_runs ORDER BY run_id DESC LIMIT 1
        """)
            ).scalar_one()
            == "partial"
        )
        assert (
            conn.execute(
                text("""
            SELECT count(*) FROM core.hero_stats_daily s
            JOIN core.patches p USING (patch_id) WHERE p.version = 'test-original'
        """)
            ).scalar_one()
            == 24
        )


def test_m2_persists_only_complete_windows(warehouse):
    from mlbb_lab.modules.m2_patch_impact import DAYS, run_patch_impact

    engine, _ = warehouse
    with engine.begin() as conn:
        patch_id = conn.execute(
            text("""
            INSERT INTO core.patches (version, server, release_date)
            VALUES ('test-m2', 'original', DATE '2026-07-01') RETURNING patch_id
        """)
        ).scalar_one()
        snapshot_id = conn.execute(
            text("""
            WITH run AS (INSERT INTO raw.ingestion_runs (job) VALUES ('hero_stats')
                         RETURNING run_id)
            INSERT INTO raw.snapshots
                (source, url, fetched_at, http_status, payload_bytes, sha256, run_id)
            SELECT 'hero_stats', 'https://example.test/m2', now(), 200, ''::bytea,
                   repeat('0', 64), run_id FROM run RETURNING snapshot_id
        """)
        ).scalar_one()
        heroes = (
            conn.execute(
                text("""
            INSERT INTO core.heroes (slug, name, roles, lanes)
            SELECT 'test-' || n, 'Test ' || n, ARRAY['Mage'], ARRAY['Mid']
            FROM generate_series(1, 4) AS n ORDER BY n RETURNING hero_id
        """)
            )
            .scalars()
            .all()
        )
        target = heroes[0]
        conn.execute(
            text("""
            INSERT INTO core.patch_changes (patch_id, hero_id, change_type, raw_text, snapshot_id)
            VALUES (:patch, :target, 'buff', 'Test buff', :snapshot)
        """),
            {"patch": patch_id, "target": target, "snapshot": snapshot_id},
        )

    assert run_patch_impact(engine, patch_id, target, "glory", 1, "win_rate") == (0, 0, [], [])
    with engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO core.hero_stats_daily
                (snapshot_date, hero_id, rank_tier, window_days, win_rate, pick_rate,
                 ban_rate, source, snapshot_id)
            VALUES (DATE '2026-07-01' + :relative_day, :hero_id, 'glory', 1, :rate, 1, 1,
                    'hero_stats', :snapshot)
        """),
            [
                {
                    "relative_day": day,
                    "hero_id": hero,
                    "snapshot": snapshot_id,
                    "rate": 50 + 0.05 * day + (3 if day > 0 and hero == target else 0),
                }
                for hero in heroes
                for day in DAYS
            ],
        )
    for _ in range(2):
        pre, post, overlap, results = run_patch_impact(
            engine, patch_id, target, "glory", 1, "win_rate"
        )
        assert (pre, post, overlap) == (7, 13, [])
        assert [result.effect for result in results] == pytest.approx([3, 3])
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM analytics.patch_effects")).scalar_one() == 2
