from collections import defaultdict
from datetime import date
from statistics import fmean, pvariance

from scipy.stats import beta
from sqlalchemy import Engine, text

from mlbb_lab.collectors.hero_stats import SOURCE

K_VALUES = (100_000, 1_000_000, 10_000_000)
MODEL_VERSION = "m1-v1"


def fit_prior(rates: list[float]) -> tuple[float, float]:
    if len(rates) < 2:
        return 0.5, 20.0
    mean = min(0.999, max(0.001, fmean(rates)))
    variance = pvariance(rates)
    strength = mean * (1 - mean) / variance - 1 if variance else 1000.0
    return mean, min(1000.0, max(2.0, strength))


def posterior(win_rate: float, pick_rate: float, k: int, mean: float, strength: float):
    n_eff = pick_rate / 100 * k
    wins = win_rate / 100 * n_eff
    alpha = wins + mean * strength
    beta_shape = n_eff - wins + (1 - mean) * strength
    low, high = beta.ppf([0.025, 0.975], alpha, beta_shape)
    return {
        "n_eff": n_eff,
        "shrunk_wr": 100 * alpha / (alpha + beta_shape),
        "ci_low": float(low * 100),
        "ci_high": float(high * 100),
    }


def run_m1(engine: Engine, day: date) -> int:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1147, :day)"), {"day": day.toordinal()})
        stats = conn.execute(
            text("""
            SELECT s.hero_id, s.rank_tier, s.window_days, s.source, s.win_rate,
                   s.pick_rate, h.roles[1] AS role
            FROM core.hero_stats_daily s JOIN core.heroes h USING (hero_id)
            WHERE s.snapshot_date = :day AND s.source = :source
        """),
            {"day": day, "source": SOURCE},
        ).all()
        if not stats:
            raise ValueError(f"No core hero stats for {day}")
        role_rates: defaultdict[tuple, list[float]] = defaultdict(list)
        global_rates: defaultdict[tuple, list[float]] = defaultdict(list)
        for row in stats:
            group = (row.rank_tier, row.window_days, row.source)
            rate = float(row.win_rate) / 100
            global_rates[group].append(rate)
            role_rates[(*group, row.role)].append(rate)
        role_priors = {key: fit_prior(rates) for key, rates in role_rates.items() if len(rates) > 1}
        global_priors = {key: fit_prior(rates) for key, rates in global_rates.items()}
        results = []
        for row in stats:
            group = (row.rank_tier, row.window_days, row.source)
            mean, strength = role_priors.get((*group, row.role), global_priors[group])
            for k in K_VALUES:
                results.append(
                    {
                        "snapshot_date": day,
                        "hero_id": row.hero_id,
                        "rank_tier": row.rank_tier,
                        "window_days": row.window_days,
                        "source": row.source,
                        "raw_wr": row.win_rate,
                        "prior_mean": mean * 100,
                        "prior_strength": strength,
                        "k_assumption": k,
                        "model_version": MODEL_VERSION,
                        **posterior(float(row.win_rate), float(row.pick_rate), k, mean, strength),
                    }
                )
        conn.execute(
            text("""
            DELETE FROM analytics.hero_wr_shrunk WHERE snapshot_date = :day AND source = :source
        """),
            {"day": day, "source": SOURCE},
        )
        conn.execute(
            text("""
            INSERT INTO analytics.hero_wr_shrunk
                (snapshot_date, hero_id, rank_tier, window_days, source, raw_wr, n_eff, prior_mean,
                 prior_strength, shrunk_wr, ci_low, ci_high, k_assumption, model_version)
            VALUES (:snapshot_date, :hero_id, :rank_tier, :window_days, :source, :raw_wr, :n_eff,
                    :prior_mean, :prior_strength, :shrunk_wr, :ci_low, :ci_high,
                    :k_assumption, :model_version)
        """),
            results,
        )
    return len(results)
