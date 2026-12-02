"""Create the warehouse for hero stats and M1."""

from alembic import op

revision = "0001_warehouse"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    for schema in ("raw", "core", "analytics"):
        op.execute(f"CREATE SCHEMA {schema}")
    op.execute("""
        CREATE TABLE raw.ingestion_runs (
            run_id BIGSERIAL PRIMARY KEY,
            job TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ,
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'success', 'partial', 'failed')),
            rows_fetched INT NOT NULL DEFAULT 0,
            rows_written INT NOT NULL DEFAULT 0,
            error TEXT,
            git_sha TEXT
        )
    """)
    op.execute("""
        CREATE TABLE raw.snapshots (
            snapshot_id BIGSERIAL PRIMARY KEY,
            source TEXT NOT NULL,
            url TEXT NOT NULL,
            fetched_at TIMESTAMPTZ NOT NULL,
            http_status INT NOT NULL,
            content_type TEXT,
            payload_json JSONB,
            payload_text TEXT,
            payload_bytes BYTEA NOT NULL,
            sha256 CHAR(64) NOT NULL,
            run_id BIGINT NOT NULL REFERENCES raw.ingestion_runs,
            UNIQUE (source, url, sha256)
        )
    """)
    op.execute("CREATE INDEX ON raw.snapshots (source, fetched_at DESC)")
    op.execute("""
        CREATE TABLE raw.snapshot_observations (
            run_id BIGINT NOT NULL REFERENCES raw.ingestion_runs,
            snapshot_id BIGINT NOT NULL REFERENCES raw.snapshots,
            fetched_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (run_id, snapshot_id)
        )
    """)
    op.execute("""
        CREATE TABLE core.heroes (
            hero_id SERIAL PRIMARY KEY,
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            roles TEXT[] NOT NULL,
            lanes TEXT[] NOT NULL,
            release_date DATE,
            is_active BOOL NOT NULL DEFAULT TRUE
        )
    """)
    op.execute("""
        CREATE TABLE core.patches (
            patch_id SERIAL PRIMARY KEY,
            version TEXT NOT NULL,
            server TEXT NOT NULL CHECK (server IN ('original', 'advance')),
            release_date DATE NOT NULL,
            season INT,
            UNIQUE (version, server)
        )
    """)
    op.execute("""
        CREATE TABLE core.hero_stats_daily (
            snapshot_date DATE NOT NULL,
            hero_id INT NOT NULL REFERENCES core.heroes,
            rank_tier TEXT NOT NULL,
            window_days INT NOT NULL CHECK (window_days > 0),
            win_rate NUMERIC(6,3) NOT NULL CHECK (win_rate BETWEEN 0 AND 100),
            pick_rate NUMERIC(6,3) NOT NULL CHECK (pick_rate BETWEEN 0 AND 100),
            ban_rate NUMERIC(6,3) NOT NULL CHECK (ban_rate BETWEEN 0 AND 100),
            patch_id INT REFERENCES core.patches,
            source TEXT NOT NULL,
            snapshot_id BIGINT NOT NULL REFERENCES raw.snapshots,
            PRIMARY KEY (snapshot_date, hero_id, rank_tier, window_days, source)
        )
    """)
    op.execute("CREATE INDEX ON core.hero_stats_daily (hero_id, snapshot_date)")
    op.execute("""
        CREATE TABLE core.hero_stats_quality (
            snapshot_date DATE PRIMARY KEY,
            suspect BOOL NOT NULL,
            warnings TEXT[] NOT NULL,
            checked_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE analytics.hero_wr_shrunk (
            snapshot_date DATE NOT NULL,
            hero_id INT NOT NULL REFERENCES core.heroes,
            rank_tier TEXT NOT NULL,
            window_days INT NOT NULL,
            source TEXT NOT NULL,
            raw_wr NUMERIC(6,3) NOT NULL,
            n_eff NUMERIC NOT NULL,
            prior_mean NUMERIC(6,3) NOT NULL,
            prior_strength NUMERIC NOT NULL,
            shrunk_wr NUMERIC(6,3) NOT NULL,
            ci_low NUMERIC(6,3) NOT NULL,
            ci_high NUMERIC(6,3) NOT NULL,
            k_assumption NUMERIC NOT NULL,
            model_version TEXT NOT NULL,
            PRIMARY KEY (snapshot_date, hero_id, rank_tier, window_days, source, k_assumption)
        )
    """)
    op.execute("""
        CREATE VIEW core.v_patch_calendar AS
        SELECT patch_id, version, release_date,
               lead(release_date) OVER (ORDER BY release_date, patch_id) - 1 AS end_date
        FROM core.patches WHERE server = 'original'
    """)
    op.execute("""
        CREATE VIEW analytics.v_meta_now AS
        SELECT h.slug, h.name, h.roles, h.lanes, s.win_rate, s.pick_rate, s.ban_rate,
               s.snapshot_date, s.source
        FROM core.hero_stats_daily s JOIN core.heroes h USING (hero_id)
        WHERE s.rank_tier = 'glory' AND s.window_days = 7
          AND s.snapshot_date = (SELECT max(snapshot_date) FROM core.hero_stats_daily
                                 WHERE rank_tier = 'glory' AND window_days = 7)
    """)


def downgrade():
    op.execute("DROP VIEW analytics.v_meta_now")
    op.execute("DROP VIEW core.v_patch_calendar")
    for table in (
        "analytics.hero_wr_shrunk",
        "core.hero_stats_quality",
        "core.hero_stats_daily",
        "core.patches",
        "core.heroes",
        "raw.snapshot_observations",
        "raw.snapshots",
        "raw.ingestion_runs",
    ):
        op.execute(f"DROP TABLE {table}")
    for schema in ("analytics", "core", "raw"):
        op.execute(f"DROP SCHEMA {schema}")
