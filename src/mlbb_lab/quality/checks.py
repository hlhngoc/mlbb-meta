from datetime import date

from sqlalchemy import Engine, text

from mlbb_lab.collectors.hero_stats import SOURCE
from mlbb_lab.settings import Settings


def check_stats(engine: Engine, day: date, settings: Settings) -> list[str]:
    warnings = []
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1147, :day)"), {"day": day.toordinal()})
        params = {"day": day, "source": SOURCE}
        groups = conn.execute(
            text("""
            SELECT rank_tier, window_days, count(*) AS hero_count,
                   sum(pick_rate) AS picks, sum(ban_rate) AS bans, avg(win_rate) AS mean_win
            FROM core.hero_stats_daily WHERE snapshot_date = :day AND source = :source
            GROUP BY rank_tier, window_days ORDER BY rank_tier, window_days
        """),
            params,
        ).all()
        if not groups:
            raise ValueError(f"No core hero stats for {day}")
        active: int = conn.execute(
            text("SELECT count(*) FROM core.heroes WHERE is_active")
        ).scalar_one()
        for row in groups:
            label = f"{row.rank_tier}/{row.window_days}d"
            if abs(row.hero_count - active) > 2:
                warnings.append(
                    f"{label}: {row.hero_count} heroes, expected approximately {active}"
                )
            if abs(float(row.picks) - settings.pick_total) > settings.pick_tolerance:
                warnings.append(f"{label}: pick-rate sum {row.picks}%")
            # The aggregate 'all' tier has no single expected ban count.
            ban_total = {"epic": 600, "legend": 600, "mythic": 1000, "honor": 1000, "glory": 1000}
            expected_bans = ban_total.get(row.rank_tier)
            if expected_bans is not None and abs(float(row.bans) - expected_bans) > (
                settings.ban_tolerance
            ):
                warnings.append(f"{label}: ban-rate sum {row.bans}%")
            if abs(float(row.mean_win) - 50) > 3:
                warnings.append(f"{label}: mean win rate {row.mean_win:.2f}%")
        changes = conn.execute(
            text("""
            SELECT h.slug, s.rank_tier, s.window_days, s.win_rate - p.win_rate AS delta
            FROM core.hero_stats_daily s
            JOIN core.hero_stats_daily p ON p.snapshot_date = s.snapshot_date - 1
                AND (s.hero_id, s.rank_tier, s.window_days, s.source) =
                    (p.hero_id, p.rank_tier, p.window_days, p.source)
            JOIN core.heroes h ON h.hero_id = s.hero_id
            WHERE s.snapshot_date = :day AND s.source = :source
                AND p.patch_id IS NOT DISTINCT FROM s.patch_id
                AND abs(s.win_rate - p.win_rate) > 5
            ORDER BY h.slug, s.rank_tier, s.window_days
        """),
            params,
        )
        for row in changes:
            warnings.append(f"{row.slug} {row.rank_tier}/{row.window_days}d: {row.delta:+.3f} pp")
        conn.execute(
            text("""
            INSERT INTO core.hero_stats_quality (snapshot_date, suspect, warnings)
            VALUES (:day, :suspect, :warnings)
            ON CONFLICT (snapshot_date) DO UPDATE SET suspect = EXCLUDED.suspect,
                warnings = EXCLUDED.warnings, checked_at = now()
        """),
            {**params, "suspect": bool(warnings), "warnings": warnings},
        )
    return warnings
