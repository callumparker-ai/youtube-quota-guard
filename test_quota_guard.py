"""Run: python -m unittest -v   (no Google account needed: the YouTube client is a fake)."""
import datetime as dt
import importlib
import os
import tempfile
import unittest

UTC = dt.timezone.utc
NOON = dt.datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


class FakeYouTube:
    def __init__(self, fail_title=None, fail_thumb=None):
        self.titles, self.thumbs = [], []
        self.fail_title, self.fail_thumb = fail_title, fail_thumb

    def set_title(self, video, title):
        if self.fail_title:
            raise self.fail_title
        self.titles.append((video, title))

    def set_thumbnail(self, video, path):
        if self.fail_thumb:
            raise self.fail_thumb
        self.thumbs.append((video, path))


class QuotaGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["QUOTA_GUARD_DATA"] = self.tmp.name
        import quota_guard
        self.q = importlib.reload(quota_guard)

    def tearDown(self):
        self.tmp.cleanup()

    def approved(self, **change):
        it = self.q.propose("vid123", **change)
        self.q.approve(it["id"])
        return it

    def test_nothing_unapproved_is_applied(self):
        self.q.propose("vid123", title="Waiting")
        yt = FakeYouTube()
        self.q.run(yt, now=NOON)
        self.assertEqual(yt.titles, [])

    def test_title_change_is_metered(self):
        self.approved(title="New title")
        yt = FakeYouTube()
        self.q.run(yt, now=NOON)
        self.assertEqual(yt.titles, [("vid123", "New title")])
        self.assertEqual(self.q.used_today(NOON), 51)          # videos.list 1 + videos.update 50

    def test_quota_day_follows_pacific_midnight(self):
        # 07:59 UTC on 12 Dec is still 11 Dec in California; 08:00 UTC is the new quota day
        self.assertEqual(self.q.quota_day(dt.datetime(2026, 12, 12, 7, 59, tzinfo=UTC)), "2026-12-11")
        self.assertEqual(self.q.quota_day(dt.datetime(2026, 12, 12, 8, 0, tzinfo=UTC)), "2026-12-12")

    def test_budget_keeps_the_reserve_free(self):
        for _ in range(159):                                    # 159 x 50 = 7,950 units of other work today
            self.q.meter("thumbnails.set", "other job", now=NOON)
        self.approved(title="Over budget")
        yt = FakeYouTube()
        report = self.q.run(yt, now=NOON)
        self.assertEqual(yt.titles, [])
        self.assertTrue(report[0].startswith("STOP budget"))
        self.q.run(yt, essential=True, now=NOON)                # an essential job may use the reserve
        self.assertEqual(len(yt.titles), 1)

    def test_thumbnail_slots_per_24h(self):
        for _ in range(self.q.THUMBS_PER_24H):
            self.q.meter("thumbnails.set", "other job", now=NOON - dt.timedelta(hours=2))
        self.approved(thumbnail="new.jpg")
        yt = FakeYouTube()
        report = self.q.run(yt, now=NOON)
        self.assertEqual(yt.thumbs, [])
        self.assertIn("skip thumbnails", report[0])
        self.q.run(yt, now=NOON + dt.timedelta(hours=23))       # the old calls have rolled out of the window
        self.assertEqual(len(yt.thumbs), 1)

    def test_stop_on_quota_error_and_keep_the_change(self):
        first = self.approved(title="First")
        self.approved(title="Second")
        yt = FakeYouTube(fail_title=self.q.QuotaError("quotaExceeded"))
        report = self.q.run(yt, now=NOON)
        self.assertEqual(len(report), 1)                        # stopped at once: the second was never tried
        self.assertTrue(report[0].startswith("STOP quota"))
        status = {it["id"]: it["status"] for it in self.q.load()}
        self.assertEqual(status[first["id"]], "approved")      # kept for after the reset

    def test_thumbnail_limit_starts_a_cooldown(self):
        self.approved(thumbnail="a.jpg")
        self.q.run(FakeYouTube(fail_thumb=self.q.ThumbnailLimitError("too many thumbnails recently")), now=NOON)
        free, why = self.q.thumbnail_slots(NOON + dt.timedelta(hours=1))
        self.assertEqual(free, 0)
        self.assertIn("cooling down", why)

    def test_other_errors_fail_one_item_and_carry_on(self):
        self.approved(title="Broken")
        self.approved(thumbnail="fine.jpg")
        yt = FakeYouTube(fail_title=ValueError("video not found"))
        self.q.run(yt, now=NOON)
        self.assertEqual([it["status"] for it in self.q.load()], ["failed", "done"])


if __name__ == "__main__":
    unittest.main()
