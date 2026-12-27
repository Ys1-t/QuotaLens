"""Codex calibration only, with synthetic readings and in-memory requests."""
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


def request(offset, cost, manual=False):
    return usage.Event(NOW + offset, "__default__", "fixture", "gpt", 100, 75, 20,
                       cost=cost, manual=manual)


def estimate(values, costs, *, key="weekly", now=NOW, unknown=(), sources=None):
    points = [(NOW + at, pct, end[0] if end else END) for at, pct, *end in values]
    origin = {at: "codex-log" for at, _, _ in points}
    origin.update({NOW + at: source for at, source in (sources or {}).items()})
    pool = usage.window_stats(key, points, [request(*entry) for entry in costs], now,
                              [NOW + at for at in unknown], origin)
    return usage.annotate(pool, origin)


class CodexReboundTests(unittest.TestCase):
    def test_three_second_reversal_keeps_prior_57_points_but_no_fraction_of_next_tick(self):
        values = [(-1200, 99), (-600, 42), (-598, 43), (-597, 42), (-100, 41)]
        costs = [(-900, 570), (-599, 200), (-350, 53.82, True)]
        for key in ("weekly", "short", "30d"):
            with self.subTest(key=key):
                pool = estimate(values, costs, key=key, sources={-100: "codex-cli"})
                self.assertEqual(pool["trace"], [[NOW+at, pct] for at, pct in values])
                self.assertEqual(pool["traceSources"], ["codex-log"] * 4 + ["codex-cli"])
                self.assertEqual(pool["source"], "codex-cli")
                self.assertEqual((pool["remaining"], pool["observedAt"], pool["resetAt"]), (41, NOW-100, END))
                self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["sampleTokens"]), (57, 570, 120))
                self.assertEqual((pool["sampleCount"], pool["manualCount"], pool["reason"]), (1, 0, ""))
                self.assertEqual((pool["excludedFluctuations"], pool["skipped"]), (1, 1))

    def test_two_excursions_with_multiple_highs_skip_one_whole_plateau(self):
        values = [(-1000, 90), (-900, 70), (-820, 70), (-800, 71), (-780, 72),
                  (-740, 71), (-710, 70), (-690, 71), (-680, 70), (-500, 65), (-400, 61)]
        pool = estimate(values, [(-950, 20), (-850, 100), (-725, 100), (-630, 100),
                                 (-500, 100), (-450, 4, True)])
        self.assertEqual((pool["sampleCount"], pool["manualCount"]), (2, 1))
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (24, 24))
        self.assertEqual((pool["excludedFluctuations"], pool["skipped"]), (2, 1))

    def test_return_below_baseline_at_120_seconds_starts_an_independent_interval(self):
        values = [(-1000, 90), (-900, 70), (-800, 72), (-740, 71), (-680, 69), (-500, 67)]
        pool = estimate(values, [(-950, 20), (-780, 200), (-680, 900), (-679, 2)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["sampleCount"]), (22, 22, 2))
        self.assertEqual((pool["excludedFluctuations"], pool["skipped"]), (1, 1))

    def test_latest_pending_rise_keeps_only_pre_rise_estimate_and_real_balance(self):
        values = [(-800, 99), (-200, 42), (-119, 43), (-50, 44), (0, 44)]
        costs = [(-400, 570), (-60, 999)]
        pool = estimate(values, costs, sources={0: "codex-cli"})
        self.assertEqual(pool["trace"][-2:], [[NOW-50, 44], [NOW, 44]])
        self.assertEqual((pool["remaining"], pool["observedAt"], pool["source"]), (44, NOW, "codex-cli"))
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["excludedFluctuations"]), (57, 570, 1))
        for readings in (values, values + [(1, 44)]):
            with self.subTest(repeated=len(readings)):
                ended = estimate(readings, costs, now=NOW+1)
                self.assertNotIn("excludedFluctuations", ended)
                self.assertIsNone(ended["sampleDrop"])
                self.assertEqual(ended["remaining"], 44)

    def test_ambiguous_resets_large_or_sustained_rises_never_reuse_prior_spend(self):
        anchor = [(-800, 99), (-600, 42)]
        for values in (
                [(-800, 99), (-600, 42, None), (-590, 43), (-570, 42)],
                anchor + [(-590, 43, None), (-570, 42)],
                anchor + [(-590, 43), (-570, 42, None)],
                anchor + [(-590, 43, END+1), (-570, 42)],
                anchor + [(-590, 43), (-570, 42, END+1)],
                anchor + [(-590, 43), (-580, 45), (-570, 42)],
                anchor + [(-590, 43), (-469, 42)],
                anchor + [(-590, 43), (-470, 43), (-469, 42)],
                anchor + [(-100, 44), (-99, 45)],
                anchor + [(-100, 43, None)],
        ):
            with self.subTest(values=values):
                pool = estimate(values, [(-700, 570)])
                self.assertIsNone(pool["sampleDrop"])
                self.assertIsNone(pool["sampleCost"])
                self.assertNotIn("excludedFluctuations", pool)

    def test_no_bridging_long_silence_or_crossing_a_real_reset(self):
        for key, gap in (("weekly", 21600), ("short", 9000)):
            with self.subTest(key=key):
                pool = estimate([(-gap-500, 99), (-gap-400, 42), (-350, 43), (-340, 42), (-100, 41)],
                                [(-gap-450, 570), (-200, 1)], key=key)
                self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (1, 1))
                self.assertNotIn("excludedFluctuations", pool)
        reset = NOW-400
        new = reset + usage.WEEK
        pool = estimate([(-900, 99, reset), (-410, 42, reset), (-399, 43, new),
                         (-390, 42, new), (-300, 41, new)], [(-600, 570), (-395, 2), (-350, 3)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (2, 5))
        self.assertNotIn("excludedFluctuations", pool)
        self.assertEqual(pool["traceBreaks"], [NOW-399])

    def test_old_disputes_not_reported_after_a_later_real_refill(self):
        pool = estimate([(-800, 99), (-700, 42), (-690, 43), (-680, 42),
                         (-500, 80), (-100, 70)], [(-750, 570), (-300, 10)])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (10, 10))
        self.assertNotIn("excludedFluctuations", pool)

    def test_missing_price_and_unknown_owners_still_block_their_own_intervals(self):
        values = [(-1000, 99), (-900, 90), (-800, 85), (-720, 83), (-700, 84), (-680, 82),
                  (-600, 80), (-500, 70)]
        costs = [(-950, 90), (-850, None), (-750, 20), (-690, 500), (-650, 2), (-550, 10)]
        pool = estimate(values, costs, unknown=[-920, -660, -550])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["skipped"]), (2, 20, 5))
        self.assertEqual(pool["excludedFluctuations"], 1)
        self.assertEqual(pool["reason"], "有效样本未满 3 个百分点")

    def test_imported_rounding_dip_uses_existing_exclusion_without_double_counting(self):
        values = [(-500, 80), (-400, 64, None), (-200, 63, None),
                  (-179, 64, END+1), (-150, 63), (0, 62)]
        costs = [(-450, 16), (-310, 1000), (-190, 1000), (-163, 1000), (-50, 1)]
        pool = estimate(values, costs, sources={s: "imported" for s in (-500, -400, -200)})
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["skipped"]), (17, 17, 1))
        self.assertNotIn("excludedFluctuations", pool)


if __name__ == "__main__":
    unittest.main()
