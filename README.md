# YouTube quota guard

[![tests](https://github.com/callumparker-ai/youtube-quota-guard/actions/workflows/tests.yml/badge.svg)](https://github.com/callumparker-ai/youtube-quota-guard/actions/workflows/tests.yml)

One queue for every title and thumbnail change on a YouTube channel. Jobs propose changes, a person approves them, and the guard applies approved changes only while the day's API quota and YouTube's thumbnail limits allow, always keeping a reserve for the jobs that matter most.

This is a cleaned-up, standalone version of the system that looks after my own channel. Several automated jobs work on it every day: refreshing titles and thumbnails on older videos, setting up the morning live stream and uploading replays. They all share one daily quota.

## The problem

The YouTube Data API gives each project 10,000 units a day, reset at midnight Pacific time. A title change costs about 51 units, a thumbnail 50 and an upload far more. A failed call still spends its units.

I learned this the hard way. One evening a batch job changed 45 thumbnails, hit YouTube's unpublished "too many thumbnails recently" limit, kept going, then ran the quota out. Every failed call spent units, and nothing else could touch the channel until the reset the next morning.

## How it works

- **Approval first.** Jobs only *propose* changes. Nothing is applied until a person approves it.
- **One meter for every job.** Every API call is logged with its estimated units, so the count is channel-wide, not per script.
- **Budget plus reserve.** Everyday work stops at 8,000 units. The last 2,000 are kept for essential jobs (in my case, the morning live stream), which run with `--essential`.
- **Thumbnail limits.** At most 10 thumbnail changes in any rolling 24 hours, and a 24-hour pause after YouTube says "too many thumbnails recently".
- **Stop on limit.** The first quota or rate-limit error stops the run at once, because every call after it would fail and still cost units. The change stays approved and goes through on a later run.
- **Other errors don't block the queue.** A change that fails for any other reason (a deleted video, say) is marked failed, and the run carries on with the next one.
- **The right day.** Quota days follow Pacific time, because that is when YouTube resets, not the local midnight.

## Use it

```
pip install google-api-python-client google-auth-oauthlib

python quota_guard.py propose dQw4w9WgXcQ --title "A clearer title"
python quota_guard.py propose dQw4w9WgXcQ --thumbnail thumbs/new.jpg
python quota_guard.py list
python quota_guard.py approve 3f9c2a1b
python quota_guard.py run                 # applies what the budget allows
python quota_guard.py run --essential     # may use the reserve
python quota_guard.py status
```

`run` needs your own OAuth client for the YouTube Data API: see the notes at the top of `auth.py`. The credentials and token files are in `.gitignore` and must never be committed.

## Run the tests

No Google account needed: the YouTube client is a fake.

```
python -m unittest -v
```

The tests cover the approval rule, metering, the Pacific-time reset, the budget and reserve, the rolling thumbnail window, the cooldown after a limit error, stop-on-limit and carrying on after other errors.

## Notes

- Unit costs are estimates in the `UNITS` table. Check Google's quota calculator, as YouTube changes them from time to time.
- In my live version the approval step is a Discord card with an Approve button, and the meter is shared by every script that touches the channel, including ones that do not go through this queue.
