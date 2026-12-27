"""Synthetic local ledger projections. No collector, user files or subprocesses."""
import copy
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    from token_series import collect
finally:
    sys.path.pop(0)


TODAY = "2026-12-26"
NOW = int(datetime(2026, 12, 26, 3, 15).timestamp())


def hours(*amounts):
    return list(amounts) + [0] * (24 - len(amounts))


def ledger(**tools):
    def count(day, tool):
        keys = ("in", "out", "cr", "cw", "thoughts")
        if tool not in ("codex", "codex_reserve", "openclaw", "musecode"):
            keys += ("reason",)
        return sum(day.get(k, 0) for k in keys if type(day.get(k)) is int)

    return SimpleNamespace(
        _LEDGER_CACHE={"data": {"tools": tools}},
        _ledger_token_sum=count,
        _gemini_token_total=lambda day: sum(day.get(k, 0) for k in ("in", "out", "thoughts")),
        _load_ledger=Mock(side_effect=AssertionError("ledger recovery not allowed")),
    )


class TokenSeriesTests(unittest.TestCase):
    def test_card_totals_and_model_totals_use_collector_accounting(self):
        core = ledger(
            claude={TODAY: {"in": 4, "out": 3, "cr": 8, "cw": 5, "est": 999}},
            codex={TODAY: {
                "in": 90, "cached": 70, "out": 10, "reason": 9, "hours": hours(0, 90, 10),
                "models": {"openai/gpt-5": {"in": 20, "cr": 70, "out": 10, "reason": 9}},
            }},
            codex_reserve={TODAY: {
                "in": 16, "out": 4, "reason": 2, "hours": hours(10, 10),
                "models": {"spark": {"in": 16, "out": 4, "reason": 2}},
            }},
            gemini={TODAY: {
                "in": 20, "out": 6, "cached": 19, "thoughts": 4, "hours": hours(0, 30),
                "models": {"gemini-3-pro": {"in": 20, "out": 6, "cached": 19, "thoughts": 4}},
            }},
        )
        before = copy.deepcopy(core._LEDGER_CACHE)
        data = collect(core, "today", NOW)
        self.assertEqual(core._LEDGER_CACHE, before)
        self.assertEqual((data["period"], data["now"], data["granularity"]), ("today", NOW, "hour"))
        self.assertEqual(data["labels"], [f"{TODAY}T{i:02d}" for i in range(24)])
        self.assertEqual([(r["id"], r["total"]) for r in data["tools"]],
                         [("codex", 120), ("gemini", 30), ("claude", 20)])
        codex, gemini, claude = data["tools"]
        self.assertEqual(codex["points"], [10, 100, 10, 0] + [None] * 20)
        self.assertEqual(codex["models"], [
            {"name": "openai/gpt-5", "total": 100, "points": [0, 90, 10, 0] + [None] * 20},
            {"name": "spark", "total": 20, "points": [10, 10, 0, 0] + [None] * 20},
        ])
        self.assertEqual(gemini["models"][0]["points"], [0, 30, 0, 0] + [None] * 20)
        self.assertEqual(claude["points"], [None] * 24)
        self.assertEqual(claude["models"], [])

    def test_model_hours_are_exact_or_unknown_without_estimates(self):
        day = {"in": 10, "models": {"a": {"in": 4}, "b": {"in": 6}}, "hours": hours(4, 6)}
        core = ledger(codex={TODAY: day})

        def project():
            return collect(core, "today", NOW)["tools"][0]

        multi = project()
        self.assertEqual([r["total"] for r in multi["models"]], [6, 4])
        self.assertTrue(all(r["points"] == [None] * 24 for r in multi["models"]))
        day["model_hours"] = {"b": hours(0, 6)}
        partial = project()
        self.assertEqual(partial["models"][0]["points"][:4], [0, 6, 0, 0])
        self.assertEqual(partial["models"][1]["points"], [None] * 24)
        day["models"]["a"]["hours"] = hours(4)
        day.pop("hours")
        exact = project()
        self.assertEqual(exact["points"], [4, 6, 0, 0] + [None] * 20)
        self.assertEqual(exact["models"][1]["points"][:4], [4, 0, 0, 0])
        day["hours"] = hours(6, 4)
        self.assertTrue(all(r["points"] == [None] * 24 for r in project()["models"]))

    def test_bad_evidence_and_incomplete_coverage_never_invent_distribution(self):
        main = {"out": 4, "hours": hours(1, 3), "models": {"a": {"out": 4}}}
        reserve = {"in": 6, "models": {"a": {"in": 5}}}
        core = ledger(codex={TODAY: main}, codex_reserve={TODAY: reserve})
        for invalid in (None, hours(0), hours(3), hours(7, -1), hours(5, True), [6], hours(6) + [0]):
            with self.subTest(invalid=invalid):
                reserve["hours"] = invalid
                combined = collect(core, "today", NOW)["tools"][0]
                self.assertEqual(combined["total"], 10)
                self.assertEqual(combined["points"], [None] * 24)
                self.assertEqual(combined["models"][0]["points"], [None] * 24)
        reserve["hours"] = hours(6)
        exact = collect(core, "today", NOW)["tools"][0]
        self.assertEqual(exact["points"][:4], [7, 3, 0, 0])
        self.assertEqual(exact["models"][0], {"name": "a", "total": 9, "points": [None] * 24})

    def test_local_week_and_previous_week_across_year(self):
        now = int(datetime(2026, 1, 1, 8).timestamp())
        core = ledger(codex={
            "2025-12-21": {"in": 99}, "2025-12-22": {"in": 1}, "2025-12-28": {"in": 2},
            "2025-12-29": {"in": 3}, "2025-12-31": {"in": 5, "hours": hours(0, 5)},
            "2026-01-01": {"in": 7}, "2026-01-02": {"in": 999},
        })
        previous = collect(core, "last_week", now)
        self.assertEqual(previous["tools"][0]["points"], [1, 0, 0, 0, 0, 0, 2])
        week = collect(core, "week", now)
        self.assertEqual((week["granularity"], week["labels"][0], week["labels"][-1]),
                         ("day", "2025-12-29", "2026-01-04"))
        self.assertEqual(week["tools"][0]["points"], [3, 0, 5, 7, None, None, None])
        self.assertEqual(week["tools"][0]["total"], 15)
        yesterday = collect(core, "yesterday", now)
        self.assertEqual(yesterday["labels"][-1], "2025-12-31T23")
        self.assertEqual(yesterday["tools"][0]["points"], hours(0, 5))

    def test_leap_year_month_and_future_dates(self):
        now = int(datetime(2024, 2, 28, 23).timestamp())
        core = ledger(gemini={
            "2024-01-01": {"in": 7}, "2024-02-01": {"in": 4, "models": {"m": {"in": 4}}},
            "2024-02-28": {"in": 1, "models": {"m": {"in": 1}}}, "2024-02-29": {"in": 80},
            "2024-12-02": {"in": 99},
        })
        core.range_boundaries = Mock(return_value={"today": {"start": TODAY}})
        month = collect(core, "month", now)
        self.assertEqual(month["labels"][-1], "2024-02-29")
        self.assertEqual(month["tools"][0]["points"], [4] + [0] * 26 + [1, None])
        year = collect(core, "year", now)
        self.assertEqual(year["granularity"], "month")
        self.assertEqual(year["labels"], [f"2024-{i:02d}" for i in range(1, 13)])
        self.assertEqual(year["tools"][0]["points"], [7, 5] + [None] * 10)
        self.assertEqual(year["tools"][0]["models"][0]["points"], [0, 5] + [None] * 10)
        self.assertEqual(year["tools"][0]["total"], 12)

    def test_collector_bounds_and_card_names(self):
        days = {TODAY: {"in": 12, "cached": 10}}
        core = ledger(qoder_ide=days, workbuddy_ai=days, grok_bot=days,
                      openclaw={TODAY: {"out": 11, "reason": 10}},
                      copilot={TODAY: {"out": 4, "reason": 3}})
        core.range_boundaries = Mock(return_value={
            "today": {"start": TODAY}, "week": {"start": "2026-12-21", "end": "2026-12-28"},
        })
        data = collect(core, "week", NOW)
        core.range_boundaries.assert_called_once_with()
        self.assertEqual({r["id"]: r["total"] for r in data["tools"]}, {
            "qoder": 12, "workbuddy-ai": 12, "grok-bot": 12, "openclaw": 11, "copilot": 7,
        })
        self.assertEqual(data["labels"][0], "2026-12-21")

    def test_never_exposes_sources_paths_identity_or_reloads(self):
        secrets = ["C:/Users/person", r"C:\Users\person", "private/project", "foo@host",
                   "https://host/api", "sk-test-secret", "12345678-abcd-0000-6789-123456789012"]
        day = {"in": len(secrets), "models": {name: {"in": 1} for name in secrets},
               "_sources": {"private_source": {"in": 999}}, "hours": hours(len(secrets))}
        core = ledger(codex={TODAY: day}, private_client={TODAY: day})
        with patch("builtins.open", side_effect=AssertionError("disk access")):
            result = collect(core, "today", NOW)
            text = json.dumps(result)
            for secret in secrets + ["private_source", "private_client"]:
                self.assertNotIn(secret, text)
            model, = result["tools"][0]["models"]
            self.assertEqual(model, {"name": "unknown", "total": len(secrets), "points": [None] * 24})
            core._LEDGER_CACHE["data"] = None
            self.assertEqual(collect(core, "today", NOW)["tools"], [])
            core._load_ledger.assert_not_called()
            with self.assertRaises(ValueError):
                collect(core, "all", NOW)


if __name__ == "__main__":
    unittest.main()
