"""One pass over synthetic account histories, with all persistence in SQLite RAM."""

from contextlib import ExitStack, closing, nullcontext, redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_antigravity as ag
    import account_usage as usage
    import quota_clients
    import quota_local as local
    import quota_local_agy as local_ag
    import quota_poll
    import quota_timeline as timeline
finally:
    sys.path.pop(0)


A, B, G = ("a" * 16, "b" * 16, "c" * 16)
HOME = Path("synthetic-home").absolute()
PERIODS = ("today", "7d", "30d", "month")
MODEL = "gemini-4-neon"


def stamp(day, hour=0):
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:00").timestamp())


def rate(model, tier, inp):
    scale = (2 if tier == "fast" else 1) * (3 if inp > 150 else 1)
    return {"in": 3*scale, "cache_read": .5*scale, "out": 8*scale}, inp > 150, False, 150


def cost(price, inp, cached, out):
    return ((inp-cached)*price["in"] + cached*price["cache_read"] + out*price["out"])/1e6


def projection(data):
    return {**{key: data[key] for key in ("period", "since", "links", "eligible", "slotUsage", "warnings",
                                          "unassigned", "source", "latest") if key in data},
            "accounts": [{key: row[key] for key in ("id", "models", "daily", "basis")}
                         for row in data["accounts"]]}


class AccountPeriodTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "windows"), *sys.path]))

    def run_report(self, now, period, *, combined=False, cli=False, broken=False, old_only=False):
        today = usage.period_start("today", now)
        month = usage.period_start("month", now)
        week = usage.period_start("7d", now)
        thirty = usage.period_start("30d", now)
        primary = lambda s: (s, "切号成功记录") if s in (A, B) else (None, "缺少该时段的账号证据")
        resolve = Mock(side_effect=lambda instance, at, session: primary(session))
        index = SimpleNamespace(active_id=B, warnings=[], conflict=False, resolve=resolve)
        core = SimpleNamespace(
            HOME=str(HOME), _USER_DIR=str(HOME / "state"), os=SimpleNamespace(environ={"TOKEI_HOST": "tauri"}),
            _codex_is_reserve_model=lambda model: model == "spark", _normalize=str.lower,
            _override_alias=str.lower, _exact_pricing_id=lambda name: name != "unknown",
            _codex_service_tier=lambda tier: tier or "standard", _codex_rate=Mock(side_effect=rate),
            _codex_token_cost=Mock(side_effect=cost), _quota_cost_value=float,
        )
        cuts = sorted({today, month, week, thirty})
        rows = [(t + offset, A, "gpt", 100, "standard") for t in cuts for offset in (-1, 0, 1)]
        rows += [(today-300, "manual", "gpt", 210, "fast"), (today+1, "manual", "gpt", 120, "fast"),
                 (today-1400, "missing", "gpt", 150, None), (now-200, "missing", "unknown", 200, None),
                 (now-90, B, "spark", 300, None), (now-80, B, "gpt", 140, "fast"),
                 (now-30, B, "group/private", 140, "fast")]
        if old_only:
            rows = [(thirty + 100, A, "gpt", 100, "standard")]
        links = [dict(id=B, start=today - 350, end=today+2, requests=0)]

        def read_codex(_, start, end, warnings):
            if broken:
                raise ValueError("synthetic cache unavailable")
            events = [usage.Event(t, usage.DEFAULT, owner, model, inp, 30, 80, tier)
                      for t, owner, model, inp, tier in rows if start <= t <= end]
            return events, [], False

        def read_ag(_, start, end, warnings, pricing):
            stamps = [now-300, now-150, now-75, today, today-1, week, week-1, thirty, month, month-1]
            records, sources = {}, {}
            for i, at in enumerate(stamps):
                model = MODEL if i != 6 else "gemini-unknown"
                event = ag._read_event([at, model, 410, 16, 10, 12], start, end, pricing)
                if event:
                    records[str(i)] = event
                    if i not in (4, 7):
                        sources[str(i)] = "fake-instance"
            return records, sources, {}

        with ExitStack() as stack:
            db = stack.enter_context(closing(sqlite3.connect(":memory:")))
            for statement in (*local._SCHEMA, local._AG_PROFILES):
                db.execute(statement)
            timeline.initialize(db)
            local_ag.initialize(db)
            for aid in (A, B, G):
                local.register(db, "antigravity" if aid == G else "codex",
                               aid=aid, label="fake", plan="Plus")
            db.execute("INSERT INTO agy_bindings VALUES (?,?,?,?)",
                       (ag._source_id("fake-instance"), 1, now, G))
            for aid, key, source in ((B, "weekly", "codex-cli"), (G, "gemini-weekly", "agy-cli")):
                for at, remaining in ((now - 120, 95), (now, 90)):
                    local.put(db, aid, key, at, remaining, now + 500, source)
            db.commit()
            mock = lambda obj, name, **kwargs: stack.enter_context(patch.object(obj, name, **kwargs))
            mock(usage, "read_links", return_value=(links, False))
            mock(quota_clients, "executable", return_value=None)
            capture = mock(local, "capture_native", return_value=["capture"])
            codex = mock(usage, "tokei_events", side_effect=read_codex)
            owner = mock(timeline, "retain", wraps=timeline.retain)
            mock(timeline, "index", return_value=index)
            mock(ag, "_prices", return_value=({"google/" + MODEL: rate("", "", 0)[0]}, {}))
            ag_files = mock(ag, "_ledgers", side_effect=read_ag)
            ag_owner = mock(ag, "_retain", wraps=ag._retain)
            ag_price = mock(ag, "_read_event", wraps=ag._read_event)
            if cli:
                mock(usage.time, "time", return_value=now)
                mock(local, "ledger", return_value=nullcontext(db))
                tray = mock(quota_poll, "current_summary", return_value={"timestamp": now})
                out = io.StringIO()
                with redirect_stdout(out):
                    usage.main(core, [period, "--local-only", *(["--all-periods"] if combined else [])])
                data = json.loads(out.getvalue())
                tray.assert_called_once_with(db)
            else:
                data = usage.collect(core, HOME, now, period, db=db, all_periods=combined)
            for query in (capture, codex, owner, ag_files, ag_owner):
                self.assertEqual(query.call_count, 1)
            self.assertEqual(ag_price.call_count, 10)
            self.assertTrue(db.in_transaction)
            start = codex.call_args.args[1]
            expected = [row for row in rows if start <= row[0] <= now and not broken]
            self.assertEqual(resolve.call_count, len(expected))
            self.assertEqual(core._codex_token_cost.call_count,
                             sum(row[2] != "unknown" for row in expected))
            return data

    def test_exact_parity_and_single_scan_for_each_calendar_order(self):
        for now in (stamp("2026-01-03", 8), stamp("2026-01-16", 11), stamp("2026-01-31", 23)):
            reference = {p: self.run_report(now, p) for p in PERIODS}
            self.assertEqual(len(reference["today"]["accounts"]), 3)
            self.assertEqual(reference["today"]["links"][0]["requests"], 1)
            self.assertEqual(reference["7d"]["links"][0]["requests"], 2)
            self.assertEqual(len(reference["7d"]["eligible"]), 2)
            self.assertEqual(len(reference["today"]["eligible"]), 1)
            for view in reference.values():
                self.assertEqual(set(view["slotUsage"]), {str(r["start"]) for r in view["eligible"]})
                for r in view["eligible"]:
                    self.assertEqual(view["slotUsage"][str(r["start"])]["requests"], r["requests"])
            self.assertEqual(len(reference["today"]["unassigned"]), 1)
            self.assertEqual(len(reference["30d"]["unassigned"]), 2)
            for p in PERIODS:
                with self.subTest(now=now, selected=p):
                    combined = self.run_report(now, p, combined=True)
                    other = combined.pop("_periods")
                    slices = combined.pop("_slices")
                    self.assertTrue(slices)
                    for view in [combined, *other.values()]:
                        self.check_slices(slices, view)
                    self.assertEqual(combined, reference[p])
                    self.assertEqual(set(other), set(PERIODS) - {p})
                    for name, view in other.items():
                        self.assertEqual(view, projection(reference[name]))
                        self.assertTrue(all(set(row) == {"id", "basis", "models", "daily"}
                                            for row in view["accounts"]))

    def check_slices(self, slices, view):
        allowed = {a["id"] for a in view["accounts"]} | {"codex", "antigravity"}
        self.assertLessEqual(set(slices), allowed)
        for entry in view["accounts"] + view["unassigned"]:
            public_id = entry["id"] if "id" in entry else entry["platform"]
            by_model = {}
            for day in entry["daily"]:
                totals = [0, 0, 0, 0, 0, 0]
                matched = []
                for stamp, bucket in slices[public_id].items():
                    if not stamp.startswith(day["day"]):
                        continue
                    matched.append(stamp)
                    for model, values in bucket.items():
                        running = by_model.setdefault(model, [0, 0, 0, 0, 0, 0])
                        for i, value in enumerate(values):
                            totals[i] += value
                            running[i] += value
                self.assertTrue(matched)
                self.assertEqual(len({len(stamp) for stamp in matched}), 1)
                self.assertEqual(totals[1] + totals[3], day["tokens"])
                self.assertEqual(totals[0], day["requests"])
                self.assertAlmostEqual(totals[4], day["cost"])
                self.assertEqual(totals[5], day["unknown"])
            self.assertEqual(set(by_model), {r["model"] for r in entry["models"]})
            for model in entry["models"]:
                detail = by_model[model["model"]]
                self.assertEqual(detail[:4], [model[key] for key in ("requests", "input", "cached", "output")])
                if detail[5]:
                    self.assertIsNone(model["cost"])
                else:
                    self.assertAlmostEqual(detail[4], model["cost"])

    def test_cli_preserves_tray_and_partial_reports(self):
        now = stamp("2026-03-10", 18)
        normal = self.run_report(now, "month", cli=True, broken=True)
        data = self.run_report(now, "month", combined=True, cli=True, broken=True)
        extras = data.pop("_periods")
        slices = data.pop("_slices")
        self.check_slices(slices, data)
        self.assertNotIn("codex", slices)
        self.assertEqual(data["incomplete"], ["codex"])
        self.assertEqual(data, normal)
        self.assertEqual(data["traySummary"], {"timestamp": now})
        self.assertTrue(data["accounts"][-1]["models"])
        self.assertTrue(all("traySummary" not in item for item in extras.values()))
        self.assertIn("用量记录暂不可用，已保留账号和额度历史。", extras["today"]["warnings"])

    def test_latest_is_scoped_to_the_original_codex_scan(self):
        now = stamp("2026-03-29", 15)
        data = self.run_report(now, "today", combined=True, old_only=True)
        self.assertIsNone(data["latest"])
        self.assertIsNone(data["_periods"]["7d"]["latest"])
        self.assertEqual(data["_periods"]["30d"]["latest"], usage.period_start("30d", now) + 100)

    def test_same_cutoff_keeps_hourly_and_daily_views_distinct(self):
        now = stamp("2026-02-01", 13)
        data = self.run_report(now, "today", combined=True)
        month = data["_periods"]["month"]
        self.assertEqual(month["since"], data["since"])
        self.assertEqual(month, projection(self.run_report(now, "month")))
        current = next(row for row in data["accounts"] if row["id"] == B)
        same = next(row for row in month["accounts"] if row["id"] == B)
        self.assertEqual(current["models"], same["models"])
        self.assertEqual([r["day"] for r in current["daily"]], ["2026-02-01T00", "2026-02-01T12"])
        self.assertEqual([r["day"] for r in same["daily"]], ["2026-02-01"])
        self.assertEqual(same["daily"][0]["tokens"], 120 + 300 + 140 + 3*80)
        self.assertEqual(same["daily"][0]["requests"], 3)
        self.assertIn("按时段手动归属", same["basis"])
        priced = next(row for row in same["models"] if row["model"] == "gpt")
        self.assertEqual(priced["charges"]["tiers"][0]["tier"], "fast")
        self.assertAlmostEqual(priced["cost"], ((120+140-60)*6 + 60 + 160*16)/1e6)


if __name__ == "__main__":
    unittest.main()
