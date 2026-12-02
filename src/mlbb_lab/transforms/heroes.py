import re
import unicodedata
from datetime import date, datetime

from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from mlbb_lab.collectors.heroes import SOURCE, catalog_rows


class Ratings(BaseModel):
    offense: int | None = Field(default=None, ge=0, le=10)
    durability: int | None = Field(default=None, ge=0, le=10)
    abilityEffects: int | None = Field(default=None, ge=0, le=10)
    difficulty: int | None = Field(default=None, ge=0, le=10)


class Hero(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    name: str = Field(min_length=1)
    roles: list[str] = Field(min_length=1)
    lanes: list[str]
    release: str | None = None
    ratings: Ratings | None = None
    specialties: list[str] = Field(default_factory=list)


def name_key(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name).casefold()
    return re.sub(r"[^a-z0-9]", "", normalized)


def release_date(value: str | None) -> date | None:
    if value and re.fullmatch(r"\d{1,2} [A-Za-z]+ \d{4}", value):
        return datetime.strptime(value, "%d %B %Y").date()
    return None


def transform_heroes(engine: Engine) -> int:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1147, 0)"))
        payload = conn.execute(
            text("""
            SELECT s.payload_json FROM raw.snapshots s
            JOIN raw.snapshot_observations o USING (snapshot_id)
            JOIN raw.ingestion_runs r ON r.run_id = o.run_id
            WHERE s.source = :source AND r.status = 'success'
            ORDER BY r.run_id DESC, o.fetched_at DESC LIMIT 1
        """),
            {"source": SOURCE},
        ).scalar_one_or_none()
        if payload is None:
            raise ValueError("No successful MLBBDex catalog. Run mlbb collect heroes first")
        heroes = [Hero.model_validate(row) for row in catalog_rows(payload)]
        if len({hero.slug for hero in heroes}) != len(heroes):
            raise ValueError("Duplicate MLBBDex slug")
        conn.execute(
            text("""
            INSERT INTO core.heroes (slug, name, roles, lanes, release_date)
            VALUES (:slug, :name, :roles, :lanes, :release_date)
            ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name,
                roles = EXCLUDED.roles, lanes = EXCLUDED.lanes, release_date = EXCLUDED.release_date,
                is_active = TRUE
        """),
            [
                {
                    "slug": hero.slug,
                    "name": hero.name,
                    "roles": hero.roles,
                    "lanes": hero.lanes,
                    "release_date": release_date(hero.release),
                }
                for hero in heroes
            ],
        )
        conn.execute(
            text("""
            INSERT INTO core.hero_features (hero_id, offense, durability, control, difficulty, specialties)
            SELECT hero_id, :offense, :durability, :abilityEffects, :difficulty, :specialties
            FROM core.heroes WHERE slug = :slug
            ON CONFLICT (hero_id) DO UPDATE SET offense = EXCLUDED.offense,
                durability = EXCLUDED.durability, control = EXCLUDED.control,
                difficulty = EXCLUDED.difficulty, specialties = EXCLUDED.specialties
        """),
            [
                {
                    "slug": hero.slug,
                    "specialties": hero.specialties,
                    **(hero.ratings or Ratings()).model_dump(),
                }
                for hero in heroes
            ],
        )
        conn.execute(
            text("UPDATE core.heroes SET is_active = FALSE WHERE NOT slug = ANY(:slugs)"),
            {"slugs": [hero.slug for hero in heroes]},
        )
    return len(heroes)
