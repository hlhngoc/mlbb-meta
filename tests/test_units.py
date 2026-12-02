from datetime import date
from decimal import Decimal

import httpx
import pytest

from mlbb_lab.cli import parser
from mlbb_lab.collectors.base import is_retryable
from mlbb_lab.collectors.hero_stats import RANKS, WINDOWS, collect_hero_stats
from mlbb_lab.collectors.heroes import catalog_rows
from mlbb_lab.modules.m1_shrinkage import K_VALUES, fit_prior, posterior
from mlbb_lab.transforms.hero_stats import rate_rows
from mlbb_lab.transforms.heroes import Hero, name_key, release_date

RANK_URL = "https://example.test/rank?rank=glory&days=7"


def test_dex_contract(payload):
    heroes = [Hero.model_validate(row) for row in catalog_rows(payload("mlbbdex"))]
    assert name_key(heroes[0].name) == name_key("Yi Sun-shin")
    assert release_date(heroes[0].release) is None
    assert release_date(heroes[1].release) == date(2017, 5, 3)


def test_rone_units_and_rate_validation(payload):
    data = payload("rone_rank")
    stats = rate_rows(data, RANK_URL)
    assert stats[0]["win_rate"] == Decimal("50.600200")
    assert stats[0]["pick_rate"] == Decimal("1.422800")
    assert stats[0]["ban_rate"] == Decimal("83.470200")
    data["data"]["records"][0]["data"]["main_hero_win_rate"] = 1.01
    with pytest.raises(ValueError):
        rate_rows(data, RANK_URL)


def test_pagination(payload):
    records = payload("rone_rank")["data"]["records"]

    class Pages:
        def __init__(self):
            self.calls = []

        def fetch(self, url, params):
            self.calls.append((params["rank"], params["days"], params["index"]))
            return {"code": 0, "data": {"total": 2, "records": [records[params["index"] - 1]]}}

    source = Pages()
    collect_hero_stats(source, RANK_URL)
    assert len(source.calls) == len(RANKS) * len(WINDOWS) * 2
    assert source.calls[-2:] == [("glory", 7, 1), ("glory", 7, 2)]


@pytest.mark.parametrize(("status", "retry"), [(429, True), (503, True), (403, False)])
def test_retryable_status(status, retry):
    req = httpx.Request("GET", RANK_URL)
    res = httpx.Response(status, request=req)
    with pytest.raises(httpx.HTTPStatusError) as error:
        res.raise_for_status()
    assert is_retryable(error.value) is retry


def test_m1_sensitivity():
    results = [posterior(60, 0.01, k, 0.5, 20) for k in K_VALUES]
    assert [result["n_eff"] for result in results] == pytest.approx([10, 100, 1000])
    assert results[0]["shrunk_wr"] == pytest.approx(100 * 16 / 30)
    assert all(50 < r["shrunk_wr"] < 60 for r in results)
    assert results[0]["shrunk_wr"] < results[-1]["shrunk_wr"]
    assert results[0]["ci_high"] - results[0]["ci_low"] > (
        results[-1]["ci_high"] - results[-1]["ci_low"]
    )
    assert posterior(100, 0, K_VALUES[0], 0.5, 20)["shrunk_wr"] == 50
    assert fit_prior([0.4, 0.6])[0] == 0.5
    assert fit_prior([0.5, 0.5])[1] > 0


def test_cli_backfill():
    args = parser().parse_args(
        ["backfill", "--job", "transform.hero_stats", "--from", "2026-12-03", "--to", "2026-12-10"]
    )
    assert args.start == date(2026, 12, 3)
    assert args.end == date(2026, 12, 10)


def test_patch_sources_distinguish_servers_and_preserve_text():
    from mlbb_lab.collectors.patches import patch_calendar
    from mlbb_lab.transforms.patches import hero_adjustments

    data = [
        {"version": "2.2.23", "title": "Patch Notes 2.2.23", "date": "2026-11-11"},
        {"version": "2.2.25", "title": "Patch Notes (Advanced Server)", "date": "2026-11-15"},
        {"version": "2.2.20", "title": "Patch Notes", "date": None},
    ]
    assert [
        (row["version"], row["server"])
        for row in patch_calendar({"data": data, "total": len(data)})
    ] == [("2.2.23", "original"), ("2.2.25", "advance")]
    rows = hero_adjustments(
        {
            "adjustments": [
                {
                    "slug": "xavier",
                    "type": "buff",
                    "sections": [
                        {"name": "Passive", "changes": [{"text": "Cooldown reduced."}]},
                    ],
                },
                {"slug": "xavier", "type": "buff", "intro": ""},
            ]
        }
    )
    assert rows == [
        {"slug": "xavier", "change_type": "buff", "raw_text": "Passive: Cooldown reduced."}
    ]


def test_hero_finder_excludes_favourites_and_other_lanes():
    from mlbb_lab.modules.m6_suggester import HeroProfile, suggest_heroes

    heroes = [
        HeroProfile("xavier", "Xavier", ("Mage",), ("Mid",), ("Poke",), (5, 4, 8, 5)),
        HeroProfile("gord", "Gord", ("Mage",), ("Mid",), ("Poke",), (5, 4, 8, 5)),
        HeroProfile("gusion", "Gusion", ("Assassin",), ("Mid",), ("Burst",), (8, 4, 2, 9)),
        HeroProfile("ling", "Ling", ("Assassin",), ("Jungle",), ("Burst",), (8, 4, 2, 9)),
    ]
    results = suggest_heroes(heroes, ["xavier"], "mid")
    assert [result.hero.slug for result in results] == ["gord", "gusion"]
    assert "Poke" in results[0].shared
    with pytest.raises(ValueError, match="Unknown favorite"):
        suggest_heroes(heroes, ["not-a-hero"], "mid")


def test_forbidden_diagnostics_only_report_selected_metadata(capsys):
    from mlbb_lab.cli import report_forbidden_response

    request = httpx.Request("GET", RANK_URL, headers={"User-Agent": "private-contact"})
    response = httpx.Response(
        403,
        request=request,
        text="Error code: 1010; private-response-body",
        headers={"cf-ray": "abc123-HAN", "set-cookie": "private-cookie"},
    )
    with pytest.raises(httpx.HTTPStatusError) as error:
        response.raise_for_status()
    report_forbidden_response(error.value)
    output = capsys.readouterr().err
    assert "cf-ray=abc123-HAN" in output
    assert "block-code=1010" in output
    assert "private" not in output


@pytest.mark.parametrize("patch_fails", [False, True])
def test_daily_syncs_patches_before_assigning_snapshot(monkeypatch, patch_fails):
    from mlbb_lab import cli

    calls = []
    snapshot_day = date(2026, 12, 2)

    def collect(source):
        calls.append(f"collect:{source}")
        if source == "patches" and patch_fails:
            raise ValueError("Patch source unavailable")
        return snapshot_day

    monkeypatch.setattr(cli, "collect_source", lambda _engine, _settings, source: collect(source))
    monkeypatch.setattr(cli, "transform_heroes", lambda _engine: calls.append("heroes"))

    def assign(_engine, day):
        assert day == snapshot_day
        calls.append("assign")
        return 12

    monkeypatch.setattr(cli, "apply_patch_catalog", lambda _engine: calls.append("patches"))
    monkeypatch.setattr(cli, "transform_hero_stats", assign)
    monkeypatch.setattr(cli, "report_quality", lambda *_: calls.append("quality"))
    monkeypatch.setattr(cli, "run_m1", lambda *_: calls.append("m1"))

    if patch_fails:
        with pytest.raises(ValueError, match="Patch source unavailable"):
            cli.run_daily(None, None)
    else:
        cli.run_daily(None, None)
    assert calls[:4] == ["collect:heroes", "heroes", "collect:hero_stats", "collect:patches"]
    assert calls[4:] == (
        ["assign", "quality", "m1"] if patch_fails else ["patches", "assign", "quality", "m1"]
    )
