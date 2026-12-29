# threads-scheduler

Publishes scheduled posts to two Threads accounts through the Threads API.

## How it works

- `posts/queue.json` — the queue. One entry per post.
- `images/` — images for posts (JPEG or PNG, up to 8 MB). Threads fetches them by their public GitHub URL.
- `.github/workflows/post.yml` — runs every 15 minutes and publishes every `pending` post whose time has passed. GitHub can start scheduled runs late or skip one, so a post goes out on the first run at or after its time. Posts more than 6 hours late are marked `skipped_late` instead of going out at a random hour.
- Before posting, the script checks that each token really belongs to the account named in the queue, and refuses to post otherwise.
- After each run, statuses (`posted`, `failed`, `skipped_late`) are written back into the queue.

## Queue entry

```json
{
  "id": "2026-12-28-sendthis-1",
  "account": "sendthistoaparent",
  "scheduled_at": "2026-12-28T15:00:00+02:00",
  "text": "Post text, up to 500 characters (emoji count as several).",
  "image": "images/2026-12-28-sendthis-1.png",
  "status": "pending"
}
```

`image` is optional. `scheduled_at` must include a time zone.

## One-time setup

1. Meta app → App roles → Roles → Add People → **Threads Tester**: add `sendthistoaparent` and `screenfreechildhoodclub`.
2. In each Threads account: Settings → Account → Website permissions → Invites → accept.
3. Generate a Threads access token for each account in the app dashboard.
4. In this repo: Settings → Secrets and variables → Actions → New repository secret:
   - `THREADS_TOKEN_SENDTHISTOAPARENT`
   - `THREADS_TOKEN_SCREENFREECHILDHOODCLUB`
5. Actions → **Check tokens** → Run workflow. Both accounts should show "token OK".

## Switching an account on or off

In `accounts.json`, set `"enabled": false` to pause an account: it is not checked and its pending posts are refused. Set it back to `true` to turn it on.

## Token refresh (by hand, every ~50 days)

Long-lived Threads tokens expire after 60 days. Generate fresh tokens, replace the two secrets, then run **Check tokens**.

## Manual run

Actions → **Post due Threads posts** → Run workflow (tick "dry run" to only see what would be posted).

## Carousels (several images in one post)

Use `"images"` (a list of 2-20 JPEG/PNG paths) instead of `"image"`. The text goes on the carousel as its caption.

```json
{"id": "2026-12-30-screenfree-1", "account": "screenfreechildhoodclub",
 "scheduled_at": "2026-12-30T12:30:00+02:00", "text": "caption",
 "images": ["images/2026-12-30-screenfree-1/01-cover.jpg", "images/2026-12-30-screenfree-1/02.jpg"]}
```

Slides for @screenfreechildhoodclub are made with `scripts/render_carousel.py spec.json` (cover from a Figma image + bullet slides, Poppins from `fonts/`, OFL licence in `fonts/OFL.txt`). It stops instead of rendering a slide whose text doesn't fit or uses a character the font lacks.

## Topics

Add `"topic": "Parenting Threads"` to any post (text, image or carousel) to set its Threads topic (`topic_tag`, 1-50 characters, no "." or "&"; one topic per post).
