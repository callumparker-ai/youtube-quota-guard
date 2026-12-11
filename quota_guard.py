"""YouTube quota guard: apply approved title and thumbnail changes without ever running the channel out of quota.

The YouTube Data API gives a project 10,000 units a day, reset at midnight Pacific time. Changing a title or a
thumbnail costs 50 units, a video upload far more, and a failed call still spends its units. YouTube also has an
unpublished limit on how many thumbnails one channel can change in a short time. Run several jobs against one channel
and sooner or later the important one (the morning live stream, the daily upload) finds the quota already gone.

This module puts every change through one queue:

    python quota_guard.py propose VIDEO_ID --title "New title"          # a job proposes a change
    python quota_guard.py propose VIDEO_ID --thumbnail path/to/new.jpg
    python quota_guard.py list                                          # what is waiting, approved, done, failed
    python quota_guard.py approve CHANGE_ID                             # a person approves it
    python quota_guard.py run                                           # apply approved changes the budget allows
    python quota_guard.py status                                        # units used today, room left, thumbnail slots

Rules:
  * Only approved changes are ever applied.
  * Every API call is metered (estimated units) into one log shared by every job, so the count is channel-wide.
  * Non-essential work stops at BUDGET units, leaving RESERVE units for essential jobs such as the live stream.
  * Thumbnails: at most THUMBS_PER_24H in any rolling 24 hours, and a THUMB_COOLDOWN_H pause after YouTube says
    "too many thumbnails recently".
  * Stop on limit: the first quota or rate-limit error stops the run at once. The item stays approved and is retried
    on a later run, because a failed call still costs units and the next call would fail too.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("QUOTA_GUARD_DATA", HERE / "data"))
QUEUE = DATA / "changes.json"
METER = DATA / "api_usage.jsonl"

DAILY_QUOTA = 10_000
BUDGET = 8_000              # non-essential jobs stop here ...
RESERVE = DAILY_QUOTA - BUDGET   # ... so these units are always left for essential ones
THUMBS_PER_24H = 10
THUMB_COOLDOWN_H = 24
PACIFIC = ZoneInfo("America/Los_Angeles")

# Estimated units per call. Check the official quota calculator, as YouTube changes these from time to time.
UNITS = {"videos.list": 1, "videos.update": 50, "thumbnails.set": 50, "captions.list": 50, "videos.insert": 1600}
COST = {"title": UNITS["videos.list"] + UNITS["videos.update"], "thumbnail": UNITS["thumbnails.set"]}


class QuotaError(Exception):
    """The daily quota is spent. Nothing else will work until the reset."""


class ThumbnailLimitError(Exception):
    """YouTube's unpublished 'too many thumbnails recently' limit."""


# ------------------------------------------------------------------------------------------------ meter
def quota_day(now: dt.datetime | None = None) -> str:
    """The quota day a moment belongs to: the date in Pacific time, because that is when YouTube resets."""
    return (now or dt.datetime.now(dt.timezone.utc)).astimezone(PACIFIC).date().isoformat()


def meter(call: str, job: str, ok: bool = True, note: str = "", now: dt.datetime | None = None) -> None:
    now = now or dt.datetime.now(dt.timezone.utc)
    DATA.mkdir(parents=True, exist_ok=True)
    with open(METER, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now.isoformat(timespec="seconds"), "day": quota_day(now), "call": call,
                            "units": UNITS[call], "job": job, "ok": ok, "note": note}) + "\n")


def _meter_rows() -> list[dict]:
    if not METER.exists():
        return []
    return [json.loads(line) for line in METER.read_text(encoding="utf-8").splitlines() if line.strip()]


def used_today(now: dt.datetime | None = None) -> int:
    day = quota_day(now)
    return sum(r["units"] for r in _meter_rows() if r["day"] == day)


def can_spend(units: int, essential: bool = False, now: dt.datetime | None = None) -> bool:
    """Essential jobs may use the whole daily quota; everything else stops at BUDGET."""
    ceiling = DAILY_QUOTA if essential else BUDGET
    return used_today(now) + units <= ceiling


def thumbnail_slots(now: dt.datetime | None = None) -> tuple[int, str]:
    """(slots free now, reason). Counts thumbnail calls in the last 24 h and honours the cooldown after a limit error."""
    now = now or dt.datetime.now(dt.timezone.utc)
    recent = [r for r in _meter_rows() if r["call"] == "thumbnails.set"
              and now - dt.datetime.fromisoformat(r["at"]) < dt.timedelta(hours=24)]
    limited = [r for r in recent if r["note"] == "thumbnail-limit"]
    if limited:
        until = dt.datetime.fromisoformat(limited[-1]["at"]) + dt.timedelta(hours=THUMB_COOLDOWN_H)
        if now < until:
            return 0, f"cooling down after a thumbnail limit until {until:%Y-%m-%d %H:%M} UTC"
    used = sum(1 for r in recent if r["ok"])
    return max(0, THUMBS_PER_24H - used), f"{used} of {THUMBS_PER_24H} used in the last 24 h"


# ------------------------------------------------------------------------------------------------ change queue
def load() -> list[dict]:
    return json.loads(QUEUE.read_text(encoding="utf-8")) if QUEUE.exists() else []


def save(items: list[dict]) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    QUEUE.write_text(json.dumps(items, indent=1), encoding="utf-8")


def propose(video_id: str, title: str | None = None, thumbnail: str | None = None, job: str = "manual") -> dict:
    if bool(title) == bool(thumbnail):
        raise ValueError("propose exactly one change: a title or a thumbnail")
    item = {"id": uuid.uuid4().hex[:8], "video": video_id, "kind": "title" if title else "thumbnail",
            "value": title or str(thumbnail), "job": job, "status": "waiting", "tries": 0, "last_error": ""}
    items = load()
    items.append(item)
    save(items)
    return item


def approve(change_id: str) -> bool:
    items = load()
    for it in items:
        if it["id"] == change_id and it["status"] == "waiting":
            it["status"] = "approved"
            save(items)
            return True
    return False


# ------------------------------------------------------------------------------------------------ apply
def run(client, job: str = "changes", essential: bool = False, now: dt.datetime | None = None) -> list[str]:
    """Apply approved changes in order until the budget, the thumbnail limit or an error says stop."""
    report = []
    items = load()
    for it in [i for i in items if i["status"] == "approved"]:
        units = COST[it["kind"]]
        if not can_spend(units, essential, now):
            report.append(f"STOP budget: {used_today(now)} units used, {it['id']} needs {units}")
            break
        if it["kind"] == "thumbnail":
            free, why = thumbnail_slots(now)
            if not free:
                report.append(f"skip thumbnails: {why}")
                continue
        it["tries"] += 1
        try:
            if it["kind"] == "title":
                meter("videos.list", job, now=now)
                client.set_title(it["video"], it["value"])
                meter("videos.update", job, now=now)
            else:
                client.set_thumbnail(it["video"], it["value"])
                meter("thumbnails.set", job, now=now)
            it["status"], it["last_error"] = "done", ""
            report.append(f"done {it['id']} {it['kind']} {it['video']}")
        except ThumbnailLimitError as e:
            meter("thumbnails.set", job, ok=False, note="thumbnail-limit", now=now)
            it["last_error"] = str(e)
            report.append(f"STOP thumbnail limit on {it['id']}: kept for a later run")
            break
        except QuotaError as e:
            meter(("videos.update" if it["kind"] == "title" else "thumbnails.set"), job, ok=False, note="quota", now=now)
            it["last_error"] = str(e)
            report.append(f"STOP quota on {it['id']}: kept for after the reset")
            break
        except Exception as e:                       # anything else: record it, give up on this item, carry on
            meter(("videos.update" if it["kind"] == "title" else "thumbnails.set"), job, ok=False, note="error", now=now)
            it["status"], it["last_error"] = "failed", str(e)[:200]
            report.append(f"failed {it['id']}: {it['last_error']}")
        finally:
            save(items)
    return report


class YouTubeClient:
    """The real calls, through google-api-python-client. `service` is an authorised youtube v3 service object."""

    def __init__(self, service):
        self.yt = service

    def _translate(self, err):
        text = str(err)
        if "quotaExceeded" in text or "dailyLimitExceeded" in text:
            return QuotaError(text)
        if "too many thumbnails" in text.lower() or "uploadRateLimitExceeded" in text:
            return ThumbnailLimitError(text)
        return err

    def set_title(self, video_id: str, title: str) -> None:
        try:
            snippet = self.yt.videos().list(part="snippet", id=video_id).execute()["items"][0]["snippet"]
            body = {"id": video_id, "snippet": {"title": title, "categoryId": snippet["categoryId"],
                                                "description": snippet.get("description", ""),
                                                "tags": snippet.get("tags", [])}}
            self.yt.videos().update(part="snippet", body=body).execute()
        except Exception as e:
            raise self._translate(e)

    def set_thumbnail(self, video_id: str, path: str) -> None:
        from googleapiclient.http import MediaFileUpload
        try:
            self.yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(path)).execute()
        except Exception as e:
            raise self._translate(e)


# ------------------------------------------------------------------------------------------------ command line
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="YouTube quota guard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("video")
    p.add_argument("--title")
    p.add_argument("--thumbnail")
    sub.add_parser("list")
    a_ = sub.add_parser("approve")
    a_.add_argument("change_id")
    r = sub.add_parser("run")
    r.add_argument("--essential", action="store_true", help="may use the reserve")
    sub.add_parser("status")
    a = ap.parse_args(argv)

    if a.cmd == "propose":
        it = propose(a.video, a.title, a.thumbnail)
        print(f"proposed {it['id']}: {it['kind']} for {it['video']} (waiting for approval)")
    elif a.cmd == "list":
        for it in load():
            print(f"{it['id']}  {it['status']:9} {it['kind']:9} {it['video']}  {it['value']}  {it['last_error']}")
    elif a.cmd == "approve":
        print("approved" if approve(a.change_id) else "not found or not waiting")
    elif a.cmd == "status":
        used = used_today()
        free, why = thumbnail_slots()
        print(f"quota day {quota_day()}: {used} of {DAILY_QUOTA} units used, {max(0, BUDGET - used)} left before "
              f"the budget, {RESERVE} kept in reserve | thumbnails: {free} free ({why})")
    elif a.cmd == "run":
        from googleapiclient.discovery import build   # needs your own OAuth credentials: see README
        from auth import credentials
        for line in run(YouTubeClient(build("youtube", "v3", credentials=credentials())), essential=a.essential):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
