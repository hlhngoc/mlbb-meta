from dataclasses import dataclass
from datetime import date
from statistics import fmean, pstdev

import numpy as np
from sqlalchemy import Engine, text

from mlbb_lab.collectors.hero_stats import SOURCE
from mlbb_lab.modules.m1_shrinkage import K_VALUES


@dataclass(frozen=True)
class HeroProfile:
    slug: str
    name: str
    roles: tuple[str, ...]
    lanes: tuple[str, ...]
    specialties: tuple[str, ...]
    ratings: tuple[int | None, ...]
    win_rate: float | None = None
    ban_rate: float | None = None


@dataclass(frozen=True)
class Suggestion:
    hero: HeroProfile
    score: float
    shared: tuple[str, ...]


def load_profiles(engine: Engine, day: date, rank: str, window: int) -> list[HeroProfile]:
    with engine.begin() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = conn.execute(
            text("""
            SELECT h.slug, h.name, h.roles, h.lanes, f.specialties, f.offense, f.durability,
                   f.control, f.difficulty, m.shrunk_wr, s.ban_rate
            FROM core.heroes h
            JOIN core.hero_features f USING (hero_id)
            LEFT JOIN analytics.hero_wr_shrunk m ON m.hero_id = h.hero_id
              AND m.snapshot_date = :day AND m.rank_tier = :rank AND m.window_days = :window
              AND m.source = :source AND m.k_assumption = :k
            LEFT JOIN core.hero_stats_daily s ON s.hero_id = h.hero_id
              AND s.snapshot_date = :day AND s.rank_tier = :rank AND s.window_days = :window
              AND s.source = :source
            WHERE h.is_active ORDER BY h.name
        """),
            {"day": day, "rank": rank, "window": window, "source": SOURCE, "k": K_VALUES[1]},
        )
        return [
            HeroProfile(
                row.slug,
                row.name,
                tuple(row.roles),
                tuple(row.lanes),
                tuple(row.specialties),
                (row.offense, row.durability, row.control, row.difficulty),
                float(row.shrunk_wr) if row.shrunk_wr is not None else None,
                float(row.ban_rate) if row.ban_rate is not None else None,
            )
            for row in rows
        ]


def suggest_heroes(
    heroes: list[HeroProfile],
    favorites: list[str],
    lane: str,
    difficulty: str = "any",
    specialty: str | None = None,
) -> list[Suggestion]:
    by_slug = {hero.slug: i for i, hero in enumerate(heroes)}
    if not 1 <= len(favorites) <= 5 or len(set(favorites)) != len(favorites):
        raise ValueError("Choose 1–5 distinct favorites")
    if set(favorites) - by_slug.keys():
        raise ValueError("Unknown favorite heroes")
    if difficulty not in ("any", "easy", "hard"):
        raise ValueError("Difficulty must be any, easy or hard")
    tags = [
        {f"Role · {v}" for v in hero.roles}
        | {f"Lane · {v}" for v in hero.lanes}
        | set(hero.specialties)
        for hero in heroes
    ]
    vocabulary = sorted(set().union(*tags))
    vectors = np.array(
        [
            [float(tag in tags[i]) for tag in vocabulary]
            + [value / 10 if value is not None else 0.5 for value in hero.ratings]
            for i, hero in enumerate(heroes)
        ]
    )
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors = vectors / np.where(norms == 0, 1, norms)
    favorite_indices = [by_slug[slug] for slug in favorites]
    taste = vectors[favorite_indices].mean(axis=0)
    similarity = vectors @ taste / (np.linalg.norm(taste) or 1)
    favorite_tags = set().union(*(tags[i] for i in favorite_indices))
    candidates = [
        i
        for i, hero in enumerate(heroes)
        if hero.slug not in favorites and lane.casefold() in {v.casefold() for v in hero.lanes}
    ]
    rates = [value for i in candidates if (value := heroes[i].win_rate) is not None]
    mean, std = (fmean(rates), pstdev(rates) or 1) if rates else (50.0, 1.0)
    scores = {}
    for i in candidates:
        hero = heroes[i]
        wr = (hero.win_rate - mean) / std if hero.win_rate is not None else 0
        rating = hero.ratings[-1]
        preferred = []
        if difficulty != "any":
            preferred.append(
                rating is not None and (rating <= 4 if difficulty == "easy" else rating >= 7)
            )
        if specialty:
            preferred.append(specialty in hero.specialties)
        preference = fmean(preferred) if preferred else 0
        scores[i] = (
            0.5 * float(similarity[i])
            + 0.3 * wr
            - 0.15 * (hero.ban_rate or 0) / 100
            + 0.05 * preference
        )

    chosen: list[int] = []
    remaining = set(candidates)
    while remaining and len(chosen) < 5:
        i = max(
            remaining,
            key=lambda ix: (
                0.7 * scores[ix]
                - 0.3
                * max((float(vectors[ix] @ vectors[previous]) for previous in chosen), default=0),
                scores[ix],
                heroes[ix].slug,
            ),
        )
        chosen.append(i)
        remaining.remove(i)
    return [
        Suggestion(heroes[i], scores[i], tuple(sorted(tags[i] & favorite_tags))) for i in chosen
    ]
