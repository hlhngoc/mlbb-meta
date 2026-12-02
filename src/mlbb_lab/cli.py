import argparse
import re
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from mlbb_lab.collectors.base import Collector
from mlbb_lab.collectors.hero_stats import RANKS, WINDOWS, collect_hero_stats
from mlbb_lab.collectors.heroes import collect_heroes
from mlbb_lab.collectors.patches import collect_patches
from mlbb_lab.db.engine import make_engine
from mlbb_lab.modules.m1_shrinkage import run_m1
from mlbb_lab.modules.m2_patch_impact import METRICS, POST, PRE, run_patch_impact
from mlbb_lab.modules.m6_suggester import load_profiles, suggest_heroes
from mlbb_lab.quality.checks import check_stats
from mlbb_lab.settings import Settings
from mlbb_lab.transforms.hero_stats import transform_hero_stats
from mlbb_lab.transforms.heroes import transform_heroes
from mlbb_lab.transforms.patches import transform_patches


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="mlbb")
    commands = root.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect")
    collect.add_argument("source", choices=("heroes", "hero_stats", "patches"))
    transform = commands.add_parser("transform")
    transform.add_argument("source", choices=("heroes", "hero_stats", "patches"))
    dates = transform.add_mutually_exclusive_group()
    dates.add_argument("--date", type=date.fromisoformat)
    dates.add_argument("--from", dest="start", type=date.fromisoformat)
    transform.add_argument("--to", dest="end", type=date.fromisoformat)
    backfill = commands.add_parser("backfill")
    backfill.add_argument("--job", required=True, choices=("transform.hero_stats",))
    backfill.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    backfill.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    commands.add_parser("check").add_argument("--date", type=date.fromisoformat)
    run = commands.add_parser("run")
    run.add_argument("module", choices=("m1", "m2", "m6"))
    run.add_argument("--date", type=date.fromisoformat)
    run.add_argument("--favs", nargs="+")
    run.add_argument("--lane")
    run.add_argument("--rank", choices=RANKS, default="glory")
    run.add_argument("--window", type=int, choices=WINDOWS)
    run.add_argument("--patch")
    run.add_argument("--hero")
    run.add_argument("--metric", choices=METRICS, default="win_rate")
    run.add_argument("--difficulty", choices=("any", "easy", "hard"), default="any")
    run.add_argument("--specialty")
    commands.add_parser("daily")
    return root


def collect_source(engine, settings: Settings, source: str) -> date:
    if not settings.user_agent.strip() or "example.com" in settings.user_agent:
        raise ValueError(
            "Configure USER_AGENT with your project name and contact before collecting"
        )
    fetch, url = {
        "heroes": (collect_heroes, settings.mlbbdex_url),
        "hero_stats": (collect_hero_stats, settings.rone_url),
        "patches": (collect_patches, settings.patches_url),
    }[source]
    with httpx.Client(headers={"User-Agent": settings.user_agent}, timeout=30) as client:
        with Collector(engine, client, source, settings.request_interval) as collector:
            fetch(collector, url)
        print(f"{source}: {collector.fetched} responses, {collector.written} new raw payloads")
    return collector.day


def report_quality(engine, day: date, settings: Settings) -> None:
    warnings = check_stats(engine, day, settings)
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(f"{day}: {len(warnings)} quality warnings")


def report_patch_impact(engine, args: argparse.Namespace) -> None:
    if not args.patch or not args.hero:
        raise ValueError("M2 requires --patch and --hero")
    with engine.connect() as conn:
        pair = conn.execute(
            text("""
            SELECT p.patch_id, h.hero_id FROM core.patches p CROSS JOIN core.heroes h
            WHERE p.version = :patch AND p.server = 'original' AND h.slug = :hero
        """),
            {"patch": args.patch, "hero": args.hero},
        ).one_or_none()
    if pair is None:
        raise ValueError("Unknown Original Server patch or hero")
    pre, post, overlap, results = run_patch_impact(
        engine, pair.patch_id, pair.hero_id, args.rank, args.window or 1, args.metric
    )
    print(f"{args.patch} · {args.hero} · pre {pre}/{len(PRE)}, post {post}/{len(POST)}")
    if overlap:
        print(f"Overlapping Original Server patches: {', '.join(overlap)}")
    elif not results:
        print("Insufficient daily snapshots.")
    for result in results:
        print(
            f"{result.method.upper()}: {result.effect:+.3f} pp "
            f"(95% CI {result.ci_low:+.3f}, {result.ci_high:+.3f})"
        )


def apply_patch_catalog(engine) -> None:
    patches, changes = transform_patches(engine)
    print(f"{patches} dated patches, {changes} hero changes in fetched details")


def run_daily(engine, settings: Settings) -> None:
    collect_source(engine, settings, "heroes")
    print(f"{transform_heroes(engine)} heroes")
    day = collect_source(engine, settings, "hero_stats")

    patch_error = None
    try:
        collect_source(engine, settings, "patches")
        apply_patch_catalog(engine)
    except (httpx.HTTPError, SQLAlchemyError, ValueError, TypeError, KeyError) as error:
        patch_error = error
        print("Warning: patch sync failed. Using the stored patch calendar.", file=sys.stderr)

    print(f"{day}: {transform_hero_stats(engine, day)} hero stats")
    report_quality(engine, day, settings)
    print(f"{day}: {run_m1(engine, day)} M1 rows")
    if patch_error is not None:
        raise patch_error


def execute(args: argparse.Namespace, settings: Settings) -> None:
    engine = make_engine(settings)
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    day = getattr(args, "date", None) or today
    try:
        if args.command == "collect":
            collect_source(engine, settings, args.source)
        elif args.command == "transform" and args.source in ("heroes", "patches"):
            if args.date is not None or args.start is not None or args.end is not None:
                raise ValueError("Reference transforms take no date arguments")
            if args.source == "heroes":
                print(f"{transform_heroes(engine)} heroes")
            else:
                apply_patch_catalog(engine)
        elif args.command in ("transform", "backfill"):
            if (args.start is None) != (args.end is None):
                raise ValueError("--from and --to must be provided together")
            first, last = args.start or day, args.end or day
            if last < first:
                raise ValueError("--to must be on or after --from")
            for offset in range((last - first).days + 1):
                target = first + timedelta(days=offset)
                print(f"{target}: {transform_hero_stats(engine, target)} hero stats")
        elif args.command == "check":
            report_quality(engine, day, settings)
        elif args.command == "run":
            if args.module == "m1":
                print(f"{day}: {run_m1(engine, day)} M1 rows")
            elif args.module == "m2":
                report_patch_impact(engine, args)
            else:
                if not args.favs or not args.lane:
                    raise ValueError("M6 requires --favs and --lane")
                profiles = load_profiles(engine, day, args.rank, args.window or 7)
                results = suggest_heroes(
                    profiles, args.favs, args.lane, args.difficulty, args.specialty
                )
                for i, result in enumerate(results, 1):
                    print(f"{i}. {result.hero.name} · {', '.join(result.shared)}")
        elif args.command == "daily":
            run_daily(engine, settings)
    finally:
        engine.dispose()


def report_forbidden_response(error: httpx.HTTPStatusError) -> None:
    response = error.response
    metadata = [
        f"{name}={value}"
        for name in ("content-type", "server", "cf-ray", "cf-mitigated")
        if (value := response.headers.get(name))
    ]
    # Log only known error markers. Response bodies and request headers stay out of CI logs.
    body = response.text[:25_000]
    challenge_codes = re.findall(r"(?i)error\s*(?:code\s*)?:?\s*(10(?:10|15|20))\b", body)
    if challenge_codes:
        metadata.append(f"block-code={challenge_codes[0]}")
    if metadata:
        print("mlbb: HTTP 403 response: " + ", ".join(metadata), file=sys.stderr)


def main() -> int:
    args = parser().parse_args()
    try:
        execute(args, Settings())  # type: ignore[call-arg]
    except httpx.HTTPStatusError as error:
        print(f"mlbb: {error}", file=sys.stderr)
        if error.response.status_code == 403:
            report_forbidden_response(error)
        return 1
    except (httpx.HTTPError, SQLAlchemyError, ValueError, TypeError, KeyError) as error:
        print(f"mlbb: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
