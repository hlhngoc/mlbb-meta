from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import timedelta

import numpy as np
from scipy.stats import t
from sqlalchemy import Connection, Engine, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

from mlbb_lab.collectors.hero_stats import RANKS, SOURCE, WINDOWS

METRICS = ("win_rate", "pick_rate", "ban_rate")
PRE = tuple(range(-7, 0))
POST = tuple(range(2, 15))
DAYS = PRE + POST
VERSION = "m2-v1"


@dataclass(frozen=True)
class Effect:
    method: str
    effect: float
    ci_low: float
    ci_high: float
    n_controls: int
    chart: list[dict]
    slope: float | None = None


def fit_hac(days: tuple[int, ...], design: np.ndarray, values: np.ndarray):
    """OLS with Bartlett weights by actual calendar lag, including the washout gap."""
    coefficients, _, rank, _ = np.linalg.lstsq(design, values, rcond=None)
    if rank != design.shape[1] or len(values) <= rank:
        raise ValueError("Insufficient independent observations")
    bread = np.linalg.inv(design.T @ design)
    scores = design * (values - design @ coefficients)[:, None]
    lags = np.abs(np.subtract.outer(days, days))
    bandwidth = 3
    weights = np.maximum(0, 1 - lags / (bandwidth + 1))
    covariance = bread @ (scores.T @ weights @ scores) @ bread
    errors = np.sqrt(np.maximum(0, np.diag(covariance) * len(values) / (len(values) - rank)))
    radius = t.ppf(0.975, len(values) - rank) * errors
    return coefficients, coefficients - radius, coefficients + radius


def estimate(treated: dict[int, float], controls: list[dict[int, float]]) -> list[Effect]:
    if any(day not in treated for day in DAYS):
        raise ValueError("Missing treated observations")
    time = np.array(DAYS)
    values = np.array([treated[day] for day in DAYS])
    post = (time >= 0).astype(float)
    design = np.column_stack((np.ones(len(time)), time, post, time * post))
    fit, low, high = fit_hac(DAYS, design, values)
    results = [
        Effect(
            "its",
            float(fit[2]),
            float(low[2]),
            float(high[2]),
            0,
            [
                {
                    "day": day,
                    "observed": treated[day],
                    "fitted": float(predicted),
                    "counterfactual": float(fit[0] + fit[1] * day),
                }
                for day, predicted in zip(DAYS, design @ fit, strict=True)
            ],
            slope=float(fit[3]),
        )
    ]
    balanced = [series for series in controls if all(day in series for day in DAYS)]
    if len(balanced) < 3:
        return results

    panel = np.array([[series[day] for day in DAYS] for series in balanced])
    control_mean = panel.mean(axis=0)
    gap = values - control_mean
    baseline = DAYS.index(-1)
    event = gap - gap[baseline]
    design = np.column_stack((np.ones(len(time)), post))
    fit, low, high = fit_hac(DAYS, design, gap)
    placebo = panel - (panel.sum(axis=0) - panel) / (len(panel) - 1)
    placebo -= placebo[:, baseline, None]
    lower, upper = np.quantile(placebo, [0.025, 0.975], axis=0)
    results.append(
        Effect(
            "did",
            float(fit[1]),
            float(low[1]),
            float(high[1]),
            len(panel),
            [
                {
                    "day": day,
                    "event": float(event[i]),
                    "placebo_low": float(lower[i]),
                    "placebo_high": float(upper[i]),
                }
                for i, day in enumerate(DAYS)
            ],
        )
    )
    return results


def load_slice(conn: Connection, patch_id: int, hero_id: int, rank: str, window: int, metric: str):
    if metric not in METRICS or rank not in RANKS or window not in WINDOWS:
        raise ValueError("Invalid M2 metric, rank or window")
    patch = conn.execute(
        text("""
        SELECT p.release_date, h.roles
        FROM core.patches p CROSS JOIN core.heroes h
        WHERE p.patch_id = :patch_id AND p.server = 'original' AND h.hero_id = :hero_id
          AND EXISTS (
            SELECT 1 FROM core.patch_changes c WHERE c.patch_id = p.patch_id AND c.hero_id = h.hero_id
          )
    """),
        {"patch_id": patch_id, "hero_id": hero_id},
    ).one_or_none()
    if patch is None:
        raise ValueError("No documented adjustment for this hero and Original Server patch")
    before = patch.release_date + timedelta(days=PRE[0])
    after = patch.release_date + timedelta(days=POST[-1])
    params = {
        "patch_id": patch_id,
        "hero_id": hero_id,
        "start": before,
        "end": after,
        "day": patch.release_date,
        "rank": rank,
        "window": window,
        "source": SOURCE,
        "roles": patch.roles,
    }
    overlap: list[str] = list(
        conn.execute(
            text("""
        SELECT version FROM core.patches WHERE server = 'original' AND patch_id <> :patch_id
          AND release_date BETWEEN :start AND :end ORDER BY release_date
    """),
            params,
        ).scalars()
    )
    rows = conn.execute(
        text(f"""
        SELECT s.hero_id, s.snapshot_date - CAST(:day AS date) AS relative_day, s.{metric} AS rate
        FROM core.hero_stats_daily s JOIN core.heroes h USING (hero_id)
        WHERE s.snapshot_date BETWEEN :start AND :end AND s.rank_tier = :rank
          AND s.window_days = :window AND s.source = :source
          AND (s.hero_id = :hero_id OR (
              h.roles && CAST(:roles AS text[]) AND NOT EXISTS (
                  SELECT 1 FROM core.patch_changes c
                  JOIN core.patches p USING (patch_id)
                  WHERE c.hero_id = s.hero_id AND p.server = 'original'
                    AND p.release_date BETWEEN :start AND :end
              )
          ))
    """),
        params,
    )
    series: defaultdict[int, dict[int, float]] = defaultdict(dict)
    for row in rows:
        series[row.hero_id][row.relative_day] = float(row.rate)
    target = series.pop(hero_id, {})
    return target, list(series.values()), overlap


def run_patch_impact(
    engine: Engine, patch_id: int, hero_id: int, rank: str, window: int, metric: str
):
    scope = {
        "patch_id": patch_id,
        "hero_id": hero_id,
        "rank": rank,
        "window": window,
        "metric": metric,
    }
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1148, :patch_id)"), scope)
        target, controls, overlap = load_slice(conn, patch_id, hero_id, rank, window, metric)
        observed_pre = sum(day in target for day in PRE)
        observed_post = sum(day in target for day in POST)
        conn.execute(
            text("""
            DELETE FROM analytics.patch_effects
            WHERE patch_id = :patch_id AND hero_id = :hero_id AND rank_tier = :rank
              AND window_days = :window AND metric = :metric
        """),
            scope,
        )
        if overlap or observed_pre != len(PRE) or observed_post != len(POST):
            return observed_pre, observed_post, overlap, []
        results = estimate(target, controls)
        statement = text("""
            INSERT INTO analytics.patch_effects
                (patch_id, hero_id, rank_tier, window_days, metric, method, effect,
                 ci_low, ci_high, slope, pre_days, post_days, n_controls, chart, model_version)
            VALUES (:patch_id, :hero_id, :rank, :window, :metric, :method, :effect,
                    :ci_low, :ci_high, :slope, :pre, :post, :n_controls, :chart, :version)
        """).bindparams(bindparam("chart", type_=JSONB))
        conn.execute(
            statement,
            [
                {**scope, **asdict(result), "pre": len(PRE), "post": len(POST), "version": VERSION}
                for result in results
            ],
        )
    return observed_pre, observed_post, overlap, results
