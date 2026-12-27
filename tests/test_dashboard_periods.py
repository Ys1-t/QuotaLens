"""Natural dashboard tabs share one local scan, without changing annual receipts."""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest import mock

try:
    from .test_codex_limits import USAGE
except ImportError:
    from test_codex_limits import USAGE


class Thursday(date):
    @classmethod
    def today(cls):
        return cls(2026, 4, 2)  # Monday is in March.


def expand(bundle, period):
    periods = bundle["periods"]
    result = dict(periods[period])
    if "dailyFrom" in result:
        result["daily"] = periods["all"]["daily"][result.pop("dailyFrom"):]
    return result


class DashboardPeriodsTests(unittest.TestCase):
    def setUp(self):
        # test_codex_limits imports the collector with an isolated home.
        self.cache = {"_dirty": False}
        self.ledger = {"tools": {}}
        self.patch("date", Thursday)
        self.view = self.patch("_read_scan_view", return_value=self.cache)
        self.disk = self.patch("_load_ledger_from_disk", return_value=self.ledger)
        self.compute = self.patch("compute")
        self.codex = self.patch("_codex_accounted_day_pools", wraps=USAGE._codex_accounted_day_pools)
        self.projects = self.patch("_project_day_names", wraps=USAGE._project_day_names)
        self.grok = self.patch("_grok_bot_provider_days_cache_key", return_value="fake-bot")
        self.exports = self.patch("_grok_bot_usage_days_with_exports", side_effect=lambda days: days or {})

    def patch(self, name, *args, **kwargs):
        patch = mock.patch.object(USAGE, name, *args, **kwargs)
        self.addCleanup(patch.stop)
        return patch.start()

    @staticmethod
    def command(*args):
        response = io.StringIO()
        with mock.patch.object(sys, "argv", ["usage.30s.py", "--dashboard", *args]), redirect_stdout(response):
            USAGE.dashboard()
        return json.loads(response.getvalue())

    def test_batch_equals_independent_reports_including_model_and_activity_details(self):
        days = ["2025-12-31", "2026-02-28", "2026-03-29", "2026-03-30", "2026-04-01", "2026-04-02"]
        claude, codex, provider = {}, {}, {}
        for i, day in enumerate(days, 1):
            stats = {"in": i * 10, "out": 2, "cr": 5, "cost": 0.125}
            claude[day] = dict(stats, models={"synthetic-" + str(i % 2): stats})
            codex[day] = {"in": i * 10 + 5, "out": 2, "models": {"mock-gpt": stats},
                          "hours": [i * 10 + 7] + [0] * 23}
            provider[day] = {"tokens": i, "models": {"fake": {"tokens": i, "in": i}}}
        self.cache.update({
            "claude": {"a": {"proj": "/test/mock-app", "days": claude,
                             "day_hours": {day: [0, 10] + [0] * 22 for day in days}}},
            "codex": {"b": {"proj": "/test/code", "days": codex}},
            "fake-bot": provider,
            USAGE._CURSOR_PROVIDER_DAYS_CACHE_KEY: provider,
            USAGE._ZAI_PROVIDER_DAYS_CACHE_KEY: provider,
        })
        self.ledger["tools"] = {
            "claude": {"2026-04-01": {"in": 120, "cost": 1.25, "projects": ["archived"]}},
            "opencode": {"2026-03-30": {"in": 2, "cost_cny": 1, "models": {"mock": {"cost_cny": 1}}}},
        }
        batch = self.command("--periods", "--local-only")
        self.view.assert_called_once_with(day_summaries=True)
        self.compute.assert_not_called()
        for reader in (self.disk, self.codex, self.projects, self.grok, self.exports):
            reader.assert_called_once()
        self.assertEqual(batch["today"], days[-1])
        spans = {"all": 6, "365d": 5, "7d": 3, "30d": 2, "1d": 1}
        self.assertEqual(set(batch["periods"]), set(spans))
        for period, count in spans.items():
            with self.subTest(period=period):
                self.assertEqual("daily" in batch["periods"][period], period == "all")
                report = expand(batch, period)
                self.assertEqual(report, self.command("--period", period))
                self.assertEqual([d["date"] for d in report["daily"]], days[-count:])
                self.assertEqual(report["wrapped_years"], [2026, 2025])
                self.assertEqual(report["wrapped"]["active_days"], count)
                self.assertEqual(report["wrapped"]["hours"][1], count * 10)
                self.assertEqual(report["wrapped"]["cost_cny"], int(count >= 3))
                self.assertEqual(report["wrapped"]["total_tokens"], sum(d["tokens"] for d in report["daily"]))
                self.assertEqual({r["tool"] for r in report["provider_models"]}, {"zai", "cursor"})
                self.assertTrue({"claude", "codex", "grok_bot"}.issubset(r["tool"] for r in report["models"]))
                self.assertIn("mock-app", report["wrapped"]["day_projects"][days[-1]])
                self.assertNotIn("story", report)

    def test_project_ranking_follows_cwd_in_every_live_period_without_allocating_gaps(self):
        today = "2026-04-02"
        self.cache.update({
            "codex": {
                "a": {"proj": r"\\?\D:\work\Repo", "days": {
                    today: {"in": 900, "cached": 880, "out": 40, "reason": 20, "cost": 0.4},
                    "2026-03-31": {"in": 20, "out": 1, "cost": 0.2},
                    "2025-12-31": {"in": 99, "out": 1, "cost": 0.1}}},
                "b": {"proj": "d:/work/repo/", "days": {today: {"in": 10, "out": 1, "cost": 0.1}}},
                "c": {"proj": r"E:\school\Repo", "days": {today: {"in": 5, "cost": 0.01}}},
                "no-cwd": {"proj": "", "days": {today: {"in": 77, "out": 3}}},
            },
            "claude": {"d": {"proj": r"D:\work\Repo", "days": {today: {"in": 6, "out": 3, "cost": 0.3}}}},
        })
        self.ledger["tools"] = {"hermes": {today: {"in": 70, "projects": ["archived"]}}}
        batch = self.command("--periods")
        self.assertEqual(self.projects.call_count, 1)
        for period, tokens, price in (("1d", 960, 0.8), ("7d", 981, 1.0), ("30d", 960, 0.8),
                                      ("365d", 981, 1.0), ("all", 1081, 1.1)):
            with self.subTest(period=period):
                w = batch["periods"][period]["wrapped"]
                self.assertEqual([(p["name"], p["tokens"], p["cost"]) for p in w["projects"]],
                                 [("Repo · work", tokens, price), ("Repo · school", 5, 0.01)])
                self.assertEqual(w["project_tokens"], tokens + 5)
                self.assertEqual(w["total_tokens"] - w["project_tokens"], 150)
                self.assertEqual(w["project_count"], 2)
                self.assertIn("archived", w["day_projects"][today])
                self.assertNotIn("D:", json.dumps(w))

    def test_project_coverage_includes_more_than_eight_rows_and_excludes_pi_mirrors(self):
        today = "2026-04-02"
        self.cache["pi"] = {
            str(i): {"proj": f"/tmp/project-{i}", "days": {today: {"in": i}}}
            for i in range(1, 11)
        }
        self.cache["pi"]["copy"] = {"proj": "/tmp/project-10", "mirror": True, "days": {today: {"in": 10}}}
        report = self.command("--periods")["periods"]["1d"]["wrapped"]
        self.assertEqual(report["project_count"], 10)
        self.assertEqual(report["project_tokens"], 55)
        self.assertEqual([p["tokens"] for p in report["projects"]], list(range(10, 2, -1)))

    def test_windows_heatmap_uses_same_merged_tools_as_day_total(self):
        date_key = "2026-04-02"
        self.cache.update({
            "codex": {"sample": {"days": {date_key: {"in": 120, "out": 12, "cached": 90, "reason": 5}}}},
            USAGE._GEMINI_DAYS_CACHE_KEY: {date_key: {"in": 30, "out": 5, "cached": 16, "thoughts": 7}},
        })
        self.ledger["tools"] = {"codex": {date_key: {"in": 145, "cr": 60, "out": 15, "reason": 4, "cost": 0.35}}}
        with mock.patch.object(USAGE, "_IS_WINDOWS", True), mock.patch.dict(USAGE.os.environ, TOKEI_HOST="tauri"):
            batch = self.command("--periods", "--local-only")
        day = expand(batch, "all")["daily"][0]
        self.assertEqual(day["by_tool"], {"codex": [220, 0.35], "gemini": [42, None]})
        self.assertEqual(day["tokens"], 262)
        self.assertEqual(expand(batch, "1d")["daily"][0], day)

    def test_identical_month_week_and_year_start_keep_period_labels(self):
        class NewYear(date):
            @classmethod
            def today(cls):
                return cls(2024, 1, 1)  # Monday

        self.ledger["tools"] = {"claude": {"2023-12-31": {"in": 3}, "2024-01-01": {"in": 5}}}
        with mock.patch.object(USAGE, "date", NewYear), \
                mock.patch.object(USAGE, "build_daily_costs", wraps=USAGE.build_daily_costs) as daily:
            batch = USAGE.build_dashboard_periods()
            self.assertEqual(daily.call_count, 2)
            for period in ("365d", "30d", "7d", "1d"):
                report = expand(batch, period)
                self.assertEqual(report, USAGE.build_dashboard(period))
                self.assertEqual(report["wrapped"]["period"], period)
                self.assertEqual("year_cost" in report, period == "365d")
                self.assertEqual(report["wrapped"]["total_tokens"], 5)

    def test_missing_cache_runs_one_local_scan_even_with_five_empty_ranges(self):
        self.view.return_value = None
        self.patch("_load_scan_cache", side_effect=[{"_dirty": True}, self.cache])
        batch = self.command("--periods", "--local-only")
        self.compute.assert_called_once_with(local_only=True)
        for period in batch["periods"]:
            self.assertEqual(expand(batch, period)["daily"], [])
            self.assertEqual(expand(batch, period)["wrapped"]["total_tokens"], 0)

    def test_fixed_year_keeps_separate_cursor_and_story(self):
        self.cache[USAGE._CURSOR_PROVIDER_DAYS_CACHE_KEY] = {"2025-12-31": {"tokens": 17}}
        self.ledger["tools"] = {"claude": {"2025-12-31": {"in": 2}, "2026-01-01": {"in": 5}}}
        payload = self.command("--period", "2025", "--separate-cursor")
        self.assertEqual(payload["wrapped"]["period"], "2025")
        self.assertEqual(payload["wrapped"]["total_tokens"], 2)
        self.assertEqual(payload["cursor_account_tokens"], 17)
        self.assertEqual(payload["story"]["today"], "2026-04-02")
        self.assertNotIn("periods", payload)


if __name__ == "__main__":
    unittest.main()
