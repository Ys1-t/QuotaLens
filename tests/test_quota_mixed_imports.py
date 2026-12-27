"""Codex cost calibration with late, undated quota backfill. All inputs are synthetic."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_usage as usage
finally:
    sys.path.pop(0)


NOW = 1_800_000_000
END = NOW + 3600


def estimate(rows, costs, *, unknown=(), key="weekly"):
    points = [(NOW + offset, pct, deadline) for offset, pct, deadline, *_ in rows]
    sources = {NOW + row[0]: row[3] if len(row) > 3 else "codex-log" for row in rows}
    requests = [usage.Event(NOW + offset, "__default__", "session", "gpt", 100, 75, 20, cost=cost)
                for offset, cost in costs]
    pool = usage.window_stats(key, points, requests, NOW, [NOW + offset for offset in unknown], sources)
    return usage.annotate(pool, sources)


class MixedImportTests(unittest.TestCase):
    def test_late_import_cannot_erase_59_verified_points_or_price_the_disputed_interval(self):
        start = [(-1000, 98, END), (-600, 40, END), (-571, 39, END), (-568, 40, END)]
        tail = [(-541, 39, END), (-229, 38, END), (-20, 37, END, "codex-cli")]
        # The first two drops are valid. The rebound straddles the next decline.
        # The final decline has an unowned request, like the reported 37% snapshot.
        costs = [(-900, 580), (-575, 10), (-560, 900), (-250, 50), (-50, 11)]
        for key in ("weekly", "short", "30d"):
            clean = estimate(start + tail, costs, unknown=[-48], key=key)
            self.assertEqual((clean["sampleDrop"], clean["sampleCost"]), (59, 590))
            for times in ((-561,), (-561, -558, -545)):
                with self.subTest(key=key, imported=times):
                    rows = start + [(t, 39, None, "imported") for t in times] + tail
                    mixed = estimate(rows, costs, unknown=[-48], key=key)
                    for field in ("sampleDrop", "sampleCost", "sampleTokens", "sampleCount",
                                  "skipped", "reason", "excludedFluctuations"):
                        self.assertEqual(mixed.get(field), clean[field], field)
                    self.assertEqual(mixed["trace"], [[NOW + row[0], row[1]] for row in rows])
                    self.assertEqual(mixed["traceSources"], ["codex-log"] * 4 + ["imported"] * len(times)
                                     + ["codex-log", "codex-log", "codex-cli"])
                    self.assertEqual((mixed["remaining"], mixed["observedAt"], mixed["resetAt"],
                                      mixed["source"]), (37, NOW - 20, END, "codex-cli"))

    def test_corroborated_return_never_relaxes_the_three_point_threshold(self):
        tail = [(-600, 39, END), (-597, 40, END), (-590, 39, None, "imported"),
                (-570, 39, END, "codex-cli"), (-350, 38, END), (-100, 37, END)]
        for initial, drop in ((40, 2), (41, 3)):
            with self.subTest(initial=initial):
                pool = estimate([(-900, initial, END)] + tail, [(-750, 10), (-450, 800), (-300, 5)])
                self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (drop, 15))
                self.assertEqual(pool["reason"], "有效样本未满 3 个百分点" if drop < 3 else "")

    def test_only_the_conflicting_interval_is_skipped_not_other_imported_readings(self):
        rows = [(-900, 98, END), (-600, 39, END), (-597, 40, END),
                (-590, 39, None, "imported"), (-477, 39, END),
                (-300, 38, None, "imported"), (-100, 37, END)]
        # The native return is exactly 120 seconds after the rise. The later
        # imported 38% is the only boundary separating disputed from clean costs.
        pool = estimate(rows, [(-750, 590), (-450, 800), (-200, 10)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (60, 600))
        self.assertEqual((pool["sampleCount"], pool["skipped"]), (2, 1))

    def test_import_cannot_stand_in_for_a_matching_on_time_native_confirmation(self):
        start = [(-900, 98, END), (-600, 39, END), (-597, 40, END), (-590, 39, None, "imported")]
        for tail in ([], [(-580, 39, None)], [(-580, 39, END + 1)], [(-476, 39, END)],
                     [(-580, 40, END), (-440, 40, END), (-420, 39, END)]):
            with self.subTest(tail=tail):
                pool = estimate(start + tail, [(-750, 590)])
                self.assertIsNone(pool["sampleCost"])
                self.assertIsNone(pool["sampleDrop"])
                self.assertEqual(pool["remaining"], (start + tail)[-1][1])
        no_deadlines = [(t, value, None, "imported") for t, value, *_ in start]
        pool = estimate(no_deadlines, [(-750, 590)])
        self.assertIsNone(pool["sampleCost"])
        self.assertIsNone(pool["resetAt"])

    def test_native_anchors_still_count_with_a_duplicate_baseline_or_imported_peak(self):
        for baseline in ([], [(-580, 39, None, "imported")]):
            for high in ((-570, 40, END), (-570, 40, None, "imported")):
                with self.subTest(baseline=baseline, high=high):
                    rows = [(-900, 98, END), (-600, 39, END, "codex-cli"), *baseline,
                            high, (-565, 40, None, "imported"), (-558, 39, None, "imported"),
                            (-550, 39, END), (-480, 38, END), (-360, 37, END)]
                    pool = estimate(rows, [(-700, 590), (-564, 820), (-399, 10)])
                    self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (60, 600))
                    self.assertEqual((pool["excludedFluctuations"], pool["skipped"]), (1, 1))
                    self.assertEqual(pool["trace"], [[NOW + r[0], r[1]] for r in rows])

    def test_pending_import_does_not_extend_the_clock_or_supply_a_deadline(self):
        rows = [(-800, 98, END), (-200, 39, END), (-119, 40, END),
                (-118, 39, None, "imported"), (0, 39, None, "imported")]
        pool = estimate(rows, [(-500, 590), (-100, 900)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (59, 590))
        self.assertEqual((pool["remaining"], pool["observedAt"], pool["source"]), (39, NOW, "imported"))
        self.assertEqual((pool["resetAt"], pool["validUntil"]), (None, END))
        expired = estimate([(t-1, v, *rest) for t, v, *rest in rows], [(-500, 590)])
        self.assertIsNone(expired["sampleDrop"])

    def test_unverified_or_conflicting_anchors_never_bridge_an_import(self):
        for left, high, middle, right in (
                ((-600, 39, END, "imported"), (-590, 40, END), 39, (-560, 39, END)),
                ((-600, 39, END), (-590, 40, END), 39, (-560, 39, END, "imported")),
                ((-600, 39, END), (-590, 40, None), 39, (-560, 39, END)),
                ((-600, 39, END), (-590, 40, END), 91, (-560, 39, END)),
                ((-600, 39, END), (-590, 40, END), 10, (-560, 39, END)),
                ((-600, 39, END), (-590, 40, END), 38, (-560, 39, END))):
            with self.subTest(left=left, high=high, middle=middle, right=right):
                rows = [(-900, 98, END), left, high, (-583, middle, None, "imported"), right]
                pool = estimate(rows, [(-700, 590)])
                self.assertIsNone(pool["sampleDrop"])
                self.assertNotIn("excludedFluctuations", pool)

    def test_two_independent_excursions_and_a_native_lower_return(self):
        rows = [(-900, 98, END), (-600, 39, END), (-590, 40, END),
                (-580, 38, None, "imported"), (-570, 38, END), (-565, 39, END),
                (-550, 38, None, "imported"), (-548, 38, END), (-400, 37, END), (-100, 36, END)]
        pool = estimate(rows, [(-800, 590), (-582, 700), (-450, 900), (-200, 10)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (60, 600))
        self.assertEqual((pool["excludedFluctuations"], pool["skipped"]), (2, 2))

    def test_repeated_imported_one_point_dip_is_one_dispute_and_keeps_all_raw_points(self):
        rows = [(-900, 100, END), (-600, 87, END), (-580, 86, None, "imported"),
                (-578, 86, None, "imported"), (-570, 87, END), (-540, 86, END), (-300, 85, END)]
        pool = estimate(rows, [(-800, 130), (-599, 300), (-550, 200), (-400, 10)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["skipped"]), (14, 140, 1))
        self.assertEqual(pool["trace"], [[NOW + r[0], r[1]] for r in rows])
        for changed in ((-750, 86, None, "imported"), (-580, 86, END+700, "imported")):
            with self.subTest(changed=changed):
                bad = rows.copy()
                bad[2] = changed
                if changed[0] < -600:
                    bad[1] = (-800, 87, END)
                self.assertIsNone(estimate(bad, [(-850, 130)])["sampleCost"])

    def test_real_reset_overrides_a_nearby_import_with_matching_percent(self):
        reset = NOW - 580
        new = reset + usage.WEEK
        rows = [(-1000, 98, reset), (-600, 39, reset), (-570, 40, new),
                (-565, 39, None, "imported"), (-560, 39, new), (-500, 37, new)]
        pool = estimate(rows, [(-750, 590), (-540, 20)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (2, 20))
        self.assertEqual(pool["resetAt"], new)
        self.assertEqual(pool["traceBreaks"], [NOW - 570])


if __name__ == "__main__":
    unittest.main()
