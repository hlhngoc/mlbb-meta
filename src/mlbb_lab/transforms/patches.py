from urllib.parse import urlsplit

from sqlalchemy import Engine, text

from mlbb_lab.collectors.patches import SOURCE, patch_calendar

CHANGE_TYPES = {"buff", "nerf", "adjust", "revamp", "new"}


def hero_adjustments(detail: dict) -> list[dict]:
    rows = []
    for adjustment in detail["adjustments"]:
        slug = adjustment.get("slug")
        kind = adjustment.get("type")
        if not slug or kind not in CHANGE_TYPES:
            continue
        lines = [adjustment.get("intro") or ""]
        for section in adjustment.get("sections") or []:
            for change in section.get("changes") or []:
                line = change.get("text") or " ".join(
                    str(change[key]) for key in ("label", "before", "after") if change.get(key)
                )
                if line:
                    lines.append(f"{section['name']}: {line}" if section.get("name") else line)
        body = "\n".join(line.strip() for line in lines if line.strip())
        if body:
            rows.append({"slug": slug, "change_type": kind, "raw_text": body})
    return rows


def transform_patches(engine: Engine) -> tuple[int, int]:
    count = 0
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1147, -1)"))
        snapshots = conn.execute(
            text("""
            SELECT s.snapshot_id, s.url, s.payload_json FROM raw.snapshots s
            JOIN raw.snapshot_observations o USING (snapshot_id)
            WHERE s.source = :source AND o.run_id = (
                SELECT max(run_id) FROM raw.ingestion_runs WHERE job = :source AND status = 'success'
            )
        """),
            {"source": SOURCE},
        ).all()
        catalogs = [s for s in snapshots if isinstance(s.payload_json.get("data"), list)]
        if len(catalogs) != 1:
            raise ValueError("Run mlbb collect patches first")
        patches = {
            (row["version"], row["server"]): row for row in patch_calendar(catalogs[0].payload_json)
        }
        conn.execute(
            text("""
            INSERT INTO core.patches (version, server, release_date)
            VALUES (:version, :server, :release_date)
            ON CONFLICT (version, server) DO UPDATE SET release_date = EXCLUDED.release_date
        """),
            list(patches.values()),
        )
        for snapshot in snapshots:
            if snapshot in catalogs:
                continue
            detail = snapshot.payload_json["data"]
            version = detail["version"]
            if urlsplit(snapshot.url).path.rsplit("/", 1)[-1] != version:
                raise ValueError("Patch URL and detail version disagree")
            patch_id: int = conn.execute(
                text("""
                SELECT patch_id FROM core.patches WHERE version = :version AND server = 'original'
            """),
                {"version": version},
            ).scalar_one()
            conn.execute(
                text("DELETE FROM core.patch_changes WHERE patch_id = :id"), {"id": patch_id}
            )
            rows = hero_adjustments(detail)
            if rows:
                result = conn.execute(
                    text("""
                    INSERT INTO core.patch_changes (patch_id, hero_id, change_type, raw_text, snapshot_id)
                    SELECT :patch_id, hero_id, :change_type, :raw_text, :snapshot_id
                    FROM core.heroes WHERE slug = :slug ON CONFLICT DO NOTHING
                """),
                    [
                        {**row, "patch_id": patch_id, "snapshot_id": snapshot.snapshot_id}
                        for row in rows
                    ],
                )
                count += result.rowcount
    return len(patches), count
