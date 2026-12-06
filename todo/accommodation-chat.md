# TODO: Accommodation chat and toast alerts

Status: **built** on branch `user-chat` (commit `142d678`, plus later changes). What is left is
server set-up and a few small gaps, listed under "Still open" below. Updated 2026-12-05.

The mockups below are the original proposal. The built version differs in places: one asked
price per hotel (not a range), a "meets the travel policy" tick per hotel, a nav entry that
shows only while you are in an open room (no unread count yet), and hotel pictures. See
"Policy and price" and `chat/SETUP.md` for what actually ships. For how each role uses it, see
`docs/user-journeys.md` section 7.

## Concept

An organiser researches one or more hotels. Marvin emails each hotel asking for
availability for the event dates and the number of requestors, and asks for a hold
of about 72 hours. Marvin then opens a chat room with the requestors and the
organiser, listing each hotel with its URL, so they can discuss it. They decide
whether to book at the suggested price or stay elsewhere.

Why: people usually prefer to stay in the same hotel for social reasons, and the
chat introduces travellers who don't know each other. Marvin also suggests a price
range.

**Marvin does not book hotels.** Booking is the travellers' own responsibility.

The existing UI is a DaisyUI drawer with a left nav, a role-based dashboard
(`templates/tsp/dashboard/_requester.html`, `_organiser.html`), `events/` and
`requests/<pk>/`.

## Where it appears

The natural anchor is the **Event**. An event already has organisers, and its
approved requestors are the people who need lodging. So this is a per-event
"Accommodation" feature, not a standalone chat product.

1. **Event page (organiser):** an "Accommodation" panel to add hotels, send the
   availability emails, and open the room.
2. **Request detail page (requestor):** a card shown once the request is approved,
   linking to the room.
3. **Dashboard:** a "Stay together" card in `_requester.html` and `_organiser.html`,
   with a hold countdown.
4. **Left nav:** a "Stay & chat" entry with an unread badge, under Events, visible
   only if the user is in a room.

## Mockups

### 1. Event page: organiser panel

```
┌ Events › FOSDEM 2027 ──────────────────────────────────────────────┐
│ Overview │ Requests │ Budget │ [Accommodation]                      │
├────────────────────────────────────────────────────────────────────┤
│ Accommodation               Feb 4 – Feb 8 · 9 travellers need beds  │
│                                          [ + Add hotel ]            │
│ ┌────────────────────────────────────────────────────────────────┐ │
│ │ Hotel Brussels Centre      ↗ hotel-bxl.example     €95–110/nt  │ │
│ │ 9 rooms · Feb 4–8                                              │ │
│ │ Status: ● Hold confirmed — expires in 61h      [Open chat]     │ │
│ ├────────────────────────────────────────────────────────────────┤ │
│ │ Ibis Midi                  ↗ ibis.example          €80–95/nt   │ │
│ │ Status: ◐ Email sent 2h ago, awaiting reply    [Resend]        │ │
│ ├────────────────────────────────────────────────────────────────┤ │
│ │ B&B Rue Neuve              ↗ bnb.example           €70–85/nt   │ │
│ │ Status: ○ Draft                       [Send availability email]│ │
│ └────────────────────────────────────────────────────────────────┘ │
│                                                                    │
│ Suggested range: €80–110 / night (from hotels that replied)        │
│ ┌─ How this works ───────────────────────────────────────────────┐ │
│ │ Marvin emails each hotel asking for availability and a 72h     │ │
│ │ hold. Marvin does not book. Travellers book for themselves.    │ │
│ └────────────────────────────────────────────────────────────────┘ │
│                                                                    │
│ [ Open group chat for 9 travellers + you ]                         │
└────────────────────────────────────────────────────────────────────┘
```

Status chips (DaisyUI badges): `badge-ghost` draft, `badge-warning` awaiting reply,
`badge-success` hold confirmed, `badge-error` declined or expired.

### 2. Request detail: requestor card

```
┌ Request #142 · FOSDEM 2027 · Approved ✓ ───────────────────────────┐
│ ...flights, expenses...                                            │
│ ┌─ Where will you stay? ─────────────────────────────────────────┐ │
│ │ 🏨 3 hotels are holding rooms for your group until Sat 14:00    │ │
│ │ Suggested: €80–110/night · 8 others from your event are in     │ │
│ │ the chat.                                                      │ │
│ │ [ Join the discussion ]       Not staying with the group?  ⓘ  │ │
│ └────────────────────────────────────────────────────────────────┘ │
│ ⓘ Booking is up to you. Marvin only asks hotels to hold rooms.     │
└────────────────────────────────────────────────────────────────────┘
```

- **Opt-out:** some people won't want to share lodging, so membership should be
  opt-in or opt-out.
- **Policy check:** if the travel policy caps the nightly rate, show it next to
  the suggested range.

### 3. Chat room

The current `chat/templates/chat/room.html`, extended with a hotel sidebar.

```
┌ 🏨 FOSDEM 2027 — Where to stay ──────────────────── ● 10 online ──┐
│ ┌─ Options ──────────────────┐ ┌───────────────────────────────────┤
│ │ ★ Hotel Brussels Centre    │ │ Marvin  09:02                     │
│ │   €95–110 · 12 min walk    │ │ Hi all! Three hotels are holding  │
│ │   hold ends in 61h  ↗      │ │ rooms. Rates are approximate and  │
│ │ ─────────────────────────  │ │ you book directly.                │
│ │   Ibis Midi                │ │                                   │
│ │   €80–95 · 5 min walk ↗    │ │ Ana  09:10                        │
│ │ ─────────────────────────  │ │ Brussels Centre looks nicest, who │
│ │   B&B Rue Neuve  (no reply)│ │ else is in? 🙂                    │
│ │                            │ │                                   │
│ │ Quick poll                 │ │ Tomás  09:12                      │
│ │ Brussels Centre  ████ 4    │ │ I'm in. Anyone arriving Wed?      │
│ │ Ibis Midi        ██   2    │ │                                   │
│ │ Elsewhere        █    1    │ │                                   │
│ │                            │ │ ┌───────────────────────────────┐ │
│ │ Members (10)               │ │ │ Message…              😊  Send│ │
│ │ Ana · Tomás · Priya · …    │ │ └───────────────────────────────┘ │
│ └────────────────────────────┘ └───────────────────────────────────┘
│  ⏱ Holds expire Sat 14:00. Book before then to keep the rate.       │
└─────────────────────────────────────────────────────────────────────┘
```

On mobile the sidebar collapses into a tab strip: "Chat | Hotels | Poll".
Marvin's first message should be a system post that reads as a neutral notice,
not as a member.

### 4. Dashboard card and left nav

```
Dashboard (requestor)                          Left nav
┌─ Stay together ──────────────────┐           ▸ Dashboard
│ FOSDEM 2027 · 3 options          │           ▸ Events
│ Holds expire in 61h  ▓▓▓▓▓░░░░░  │           ▸ Search
│ 3 new messages        [Open]     │           ▸ New Request
└──────────────────────────────────┘           ▸ Stay & chat  (3)
```

### 5. DaisyUI toasts for in-app warnings

`templates/base.html` currently renders Django `messages` as inline `alert` blocks
above `<main>`. They push content down and vanish on the next navigation. Move
them into a fixed toast stack. The chat uses the same container, since WebSocket
events have no page reload to carry a Django message.

```
                                         ┌──────────────────────────┐
                                         │ ⚠ Hold expires in 6h     │  toast-end toast-top
                                         │   Hotel Brussels Centre  │  alert-warning
                                         ├──────────────────────────┤
                                         │ ✓ Hotel replied: rooms   │  alert-success
                                         │   available              │
                                         ├──────────────────────────┤
                                         │ ✕ Disconnected.          │  alert-error
                                         │   Reconnecting…          │
                                         └──────────────────────────┘
```

| Type | Trigger |
|---|---|
| warning | A hold is within 24h or 6h of expiring |
| warning | The nightly rate is above the policy cap |
| info | A hotel replied, or a new member joined |
| error | The WebSocket dropped (replaces the silent reconnect) |
| error | The room was closed (code 4410) |
| success | The availability emails were sent |

Implementation notes:
- Use `<div class="toast toast-top toast-end z-50">`, with `role="status"` for most
  toasts and `role="alert"` for errors. Keep the existing `#announcer` live region
  for screen readers.
- Auto-hide after about 6s via a `data-autohide` timeout. Warnings stay until
  dismissed.
- Add a small `static/js/toast.js` exposing `marvinToast(level, text)`. Both the
  Django messages loop and the chat consumer's JS call it.

## Status (built on branch `user-chat`)

Built and covered by tests in `chat/tests.py`:

- Toasts: `templates/partials/toasts.html`, `static/js/toast.js`, Django messages rendered
  through them, chat events (disconnect, closed, hotel reply, hold warnings) raise them.
  CSS rebuilt.
- Data model: `Room.event`, `Room.opted_out`, system messages (`Message.is_system`, `level`),
  `LodgingInquiry` (hotel details and answer in one model, replacing the separate
  `Hotel` / `LodgingOption` idea), `LodgingVote`. Migration `chat/0002_lodging`.
- Organiser flow: Accommodation page (add, send, resend, enter a reply by hand, remove),
  suggested range, open, update and close the group chat. Linked from event cards and
  the organiser dashboard.
- Hotel flow: multipart text and HTML email, token pages (available, with changes, decline),
  expiry, rate limit, no traveller data sent, audit log entries.
- Requestor flow: "Where will you stay?" card, dashboard "Stay together" card, left nav entry,
  leave and rejoin.
- Chat room: hotel sidebar, quick poll, Marvin notices, mobile tabs, do-not-book notice.
- Clock: `manage.py lodging_housekeeping` (reminder, no reply, 24h and 6h warnings, expiry).
- Existing issues: tsp `login_required` on chat views, `# agsi` typo, tests added.

## Done since the first status list

- [x] Start-up warning when Redis is missing or unreachable (`chat/startup.py`, logger
      `marvin.chat`); `REDIS_REQUIRED=true` makes it a hard failure (`manage.py check` fails, so
      `deploy.sh` stops before restarting).
- [x] Apache WebSocket proxy: `apache.conf` forwards `/ws/` to `ws://127.0.0.1:5002/ws/` before
      the catch-all, and notes the modules it needs (`proxy_wstunnel`).
- [x] Deployment unit: `uvicorn[standard]` is in `pyproject.toml` and `requirements.txt`,
      `marvin-web.service` uses one consistent path (`geekos_marvin`), and `deploy.sh` installs
      and restarts the web service, housekeeping service and timer. Keep one worker unless
      load shows more are needed.
- [x] "Not available" is a button on a confirm page (POST), not a bare link, so mail scanners
      that open links cannot decline for the hotel.
- [x] `requirements.txt` now lists `channels[daphne]`, `channels-redis` and `pillow`.
- [x] `tsp/middleware.py` (two-factor onboarding fix) went into the same commit.

## Still open

Server (check these on the machine, the repo cannot tell):
- [ ] **Housekeeping timer enabled.** `systemctl list-timers marvin-housekeeping.timer`. Without
      it there are no reminders, no-reply marks, hold warnings or expiries.
- [ ] **`REDIS_URL` and `REDIS_REQUIRED=true` set in the server's `.env`** (Redis on 127.0.0.1
      with a password; see `chat/SETUP.md`). Without it, notices from the hourly job reach a
      room's log but are not pushed live.
- [ ] **Confirm live delivery:** with a room open, run `lodging_housekeeping` against a hold that is
      within 24h and check the warning toast appears without a reload. Not tested against a
      live Redis from this repo.
- [ ] **Which uvicorn?** `marvin-web.service` uses `.venv/bin/uvicorn`. If the server instead
      relies on `/usr/local/bin/uvicorn`, its Python must have all project dependencies.

Code:
- [ ] **Unread badge.** The nav entry shows (`stay_chat_count`, `chat/context_processors.py`)
      but counts open rooms, not unread messages.
- [ ] **Hold times in UTC.** `TIME_ZONE = 'UTC'`; hold times are entered and shown in UTC. Show
      them in the event's or the organiser's zone.
- [ ] **Policy cap.** The travel policy has no nightly rate cap in the code, so there is nothing
      to show beside the suggested range, and nothing checks a hotel against policy
      (`meets_policy` is taken on trust).
- [ ] **Inbound email parsing.** Deliberately left for later; the organiser types in a hotel's
      plain-email reply with "Enter their reply".
- [ ] Rooms opened before the policy tick keep their old welcome text, and their hotels start
      unticked, so travellers see no hotels until the organiser ticks them.

Housekeeping:
- [ ] Untracked files unrelated to chat: `.idea/`, `.junie/`, `sandbox.txt`, `otp-codes.txt`,
      the openSUSE CSS files, `static/img/marvin*.svg`. Review before committing. `otp-codes.txt`
      may hold secrets, so check it first.

## Hotel thumbnails (built)

100x60 picture per hotel from the page's own `og:image`, stored as a 200x120 JPEG
(`LodgingThumbnail`), fetched in the background with SSRF protection. See `chat/SETUP.md`
and `chat/thumbnails.py`. Migration `chat/0003_hotel_thumbnails`.

- [ ] Sites behind bot protection give no picture. If that is common, let the organiser
      paste a picture address by hand.

## Policy and price (built)

- `LodgingInquiry.meets_policy`: the organiser vouches for a hotel. At least one is needed to
  open the group chat, and travellers only see ticked hotels.
- `asked_rate` replaces the asked range (`asked_rate_min` / `asked_rate_max`); the old lower
  figure becomes the single price. Migration `chat/0004_one_price_and_policy`. Hotels that
  existed before it start unticked, so tick them again.
- The hotel's reply still takes a rate and an optional upper rate.
- The travel policy itself is not in the app; see "Still open" for the follow-ups.
