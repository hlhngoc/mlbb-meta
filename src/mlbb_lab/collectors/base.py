import json
import os
from datetime import UTC, date, datetime
from hashlib import sha256
from time import monotonic, sleep
from typing import cast

import httpx
from sqlalchemy import Engine, text
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential


def is_retryable(error: BaseException) -> bool:
    return isinstance(error, httpx.TransportError) or (
        isinstance(error, httpx.HTTPStatusError)
        and (error.response.status_code in (408, 429) or error.response.status_code >= 500)
    )


class Collector:
    def __init__(self, engine: Engine, client: httpx.Client, source: str, interval: float):
        self.engine = engine
        self.client = client
        self.source = source
        self.interval = interval
        self.last_request = -interval
        self.run_id = 0
        self.day: date
        self.fetched = 0
        self.written = 0

    def __enter__(self):
        with self.engine.begin() as conn:
            row = conn.execute(
                text(
                    "INSERT INTO raw.ingestion_runs (job, git_sha) "
                    "VALUES (:job, :sha) RETURNING run_id, "
                    "CAST(started_at AT TIME ZONE 'Asia/Ho_Chi_Minh' AS date) AS collection_date"
                ),
                {"job": self.source, "sha": os.getenv("GITHUB_SHA")},
            ).one()
            self.run_id = cast(int, row.run_id)
            self.day = cast(date, row.collection_date)
        return self

    def __exit__(self, exc_type, error, traceback):
        with self.engine.begin() as conn:
            conn.execute(
                text("""
                    UPDATE raw.ingestion_runs SET finished_at = now(), status = :status,
                        rows_fetched = :fetched, rows_written = :written, error = :error
                    WHERE run_id = :run_id
                """),
                {
                    "status": "success"
                    if error is None
                    else "partial"
                    if self.fetched
                    else "failed",
                    "fetched": self.fetched,
                    "written": self.written,
                    "run_id": self.run_id,
                    "error": str(error)[:2000] if error is not None else None,
                },
            )

    def fetch(self, url: str, params: dict[str, str | int] | None = None):
        for attempt in Retrying(
            stop=stop_after_attempt(5),
            wait=wait_exponential(min=2, max=30),
            retry=retry_if_exception(is_retryable),
            reraise=True,
        ):
            with attempt:
                sleep(max(0, self.interval - (monotonic() - self.last_request)))
                self.last_request = monotonic()
                response = self.client.get(url, params=params)
                if response.status_code == 429 and "Retry-After" in response.headers:
                    # Let the operator retry after the server's requested delay.
                    raise ValueError(f"Rate limit at {response.url}; Retry-After is set")
                response.raise_for_status()
                return self.store(response)
        raise RuntimeError("No HTTP attempts made")

    def store(self, response: httpx.Response):
        try:
            json.loads(response.content)
            payload_json = response.text
        except ValueError:
            payload_json = None
        values = {
            "source": self.source,
            "url": str(response.url),
            "run_id": self.run_id,
            "sha": sha256(response.content).hexdigest(),
            "status": response.status_code,
            "fetched_at": datetime.now(UTC),
            "content_type": response.headers.get("content-type"),
            "body": response.content,
            "json": payload_json,
            "text": response.text,
        }
        with self.engine.begin() as conn:
            snapshot_id: int | None = conn.execute(
                text("""
                INSERT INTO raw.snapshots
                    (source, url, fetched_at, http_status, content_type, payload_bytes,
                     payload_json, payload_text, sha256, run_id)
                VALUES (:source, :url, :fetched_at, :status, :content_type, :body,
                        CAST(:json AS jsonb), :text, :sha, :run_id)
                ON CONFLICT (source, url, sha256) DO NOTHING
                RETURNING snapshot_id
            """),
                values,
            ).scalar_one_or_none()
            inserted = snapshot_id is not None
            if snapshot_id is None:
                snapshot_id = conn.execute(
                    text("""
                    SELECT snapshot_id FROM raw.snapshots
                    WHERE source = :source AND url = :url AND sha256 = :sha
                """),
                    values,
                ).scalar_one()
            conn.execute(
                text("""
                INSERT INTO raw.snapshot_observations (run_id, snapshot_id, fetched_at)
                VALUES (:run_id, :snapshot_id, :fetched_at)
                ON CONFLICT DO NOTHING
            """),
                {**values, "snapshot_id": snapshot_id},
            )
        self.fetched += 1
        self.written += int(inserted)
        return response.json()
