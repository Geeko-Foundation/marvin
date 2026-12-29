# Chat app setup (Django Channels, no Redis)

## 1. Install
    uv add "channels[daphne]"

## 2. settings.py
    INSTALLED_APPS = [
        "daphne",          # must be first so runserver uses ASGI
        ...,
        "chat",
    ]

    ASGI_APPLICATION = "yourproject.asgi.application"

    # In-memory channel layer: fine for one server process (10–20 users is no problem).
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
            # Default is 24h, after which a long-open tab silently stops receiving.
            "CONFIG": {"group_expiry": 7 * 86400},
        }
    }

## 3. yourproject/asgi.py
    import os
    from django.core.asgi import get_asgi_application

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "yourproject.settings")
    django_asgi_app = get_asgi_application()   # init Django before importing consumers

    from channels.auth import AuthMiddlewareStack
    from channels.routing import ProtocolTypeRouter, URLRouter
    from channels.security.websocket import AllowedHostsOriginValidator
    import chat.routing

    application = ProtocolTypeRouter({
        "http": django_asgi_app,
        "websocket": AllowedHostsOriginValidator(
            AuthMiddlewareStack(URLRouter(chat.routing.websocket_urlpatterns))
        ),
    })

## 4. urls.py
    from chat.views import room
    path("chat/<uuid:room_id>/", room, name="chat-room"),

## 5. Migrate & run
    uv run manage.py makemigrations chat
    uv run manage.py migrate
    uv run manage.py runserver

Create a room in the admin, add members, open /chat/<room-uuid>/.

## How it works
- Users authenticate with their normal Django session (AuthMiddlewareStack).
- Only members of an open room can connect.
- Every message is written to `Message` *before* being broadcast, so the log is complete.
- Closing a room (admin action or `close_room(room)`) disconnects everyone and blocks
  new messages; the room and its messages stay in the DB.
- Messages are read-only in the admin; `on_delete=PROTECT` stops logs disappearing
  if a room or user is deleted.
- The page reconnects automatically after a server restart or network drop, and
  skips messages it has already shown.

## Emoji
- 😊 button opens a picker; click an emoji to insert it at the cursor.
- Typed emoticons are converted when sending: `:)` → 🙂, `:D` → 😄, `<3` → ❤️,
  `;)` → 😉, `:(` → 🙁, `xD` → 😆, `:+1:` → 👍 and more (see `EMOTICONS` in
  `templates/chat/room.html`). Only whole words are converted, so URLs aren't touched.
- The converted emoji are what gets logged.
- Database: PostgreSQL and SQLite store emoji out of the box. On **MySQL/MariaDB** the
  database and tables must use `utf8mb4`, and set
  `DATABASES["default"]["OPTIONS"] = {"charset": "utf8mb4"}`.

## Production
Run exactly **one** ASGI process, e.g. `uv run daphne yourproject.asgi:application`
(no multiple workers: the in-memory layer isn't shared between processes).
If you put a proxy in front, it must forward WebSocket upgrades (nginx:
`proxy_http_version 1.1; proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection "upgrade";`).
If you ever need several processes or servers, switch CHANNEL_LAYERS to
`channels_redis` (`uv add channels-redis`) — no code changes needed.


## Accommodation (hotels, holds, group chat)
Marvin emails hotels for availability and a courtesy hold of about 72 hours, records their
answers, and opens a group chat for the event's travellers. Marvin never books: travellers
book and pay the hotel themselves.

- **Organiser:** Events, then "Accommodation" on an event card (committee and the event's
  organisers). Add hotels, press "Send availability email", then "Open group chat".
- **Hotel:** gets a text and HTML email with three links (rooms available, available with
  changes, no availability). The pages need no login; the per-hotel token is the key. Links
  expire after 14 days. A plain reply goes to the organiser (`Reply-To`), who can type it in
  with "Enter their reply".
- **Clock:** `marvin-housekeeping.timer` runs `manage.py lodging_housekeeping` every hour
  (install it as described under "Housekeeping timer" below). It
  reminds a quiet hotel once after 48h, marks it "no reply" 48h later, posts a warning in the
  room 24h and 6h before a hold ends, and marks expired holds.
- **Afterwards:** once claims for the event have closed and everything is paid, the same command deletes
  its rooms with the messages, the members and who picked what. Only the number of picks per hotel is
  kept. The accommodation page of a later event in the same city (the part of the location before the
  comma) lists those hotels under "Popular here before", and "Ask again" fills in the form.
- **Notices:** Django messages and room events (a hotel replied, a hold ending, a dropped
  connection) appear as toasts (`static/js/toast.js`, `marvinToast(level, text)`).
- **Production:** set `REDIS_URL` (see "Redis"), or run exactly one ASGI process; the proxy must forward
  WebSockets for `/ws/`, for example Apache `ProxyPass "/ws/" "ws://127.0.0.1:PORT/ws/"`
  placed before the catch-all `ProxyPass "/"`, with `mod_proxy_wstunnel` enabled.
- Set `SITE_BASE_URL` so the links in the hotel email are absolute.
- After changing templates run the CSS build in `css_build/README.md`.

## Hotel pictures
When a hotel with a website is added, Marvin reads the preview picture the page itself
publishes (`og:image`, then `twitter:image`), keeps its own 200x120 JPEG copy in the database,
and shows it at 100x60 on the accommodation page and in the room. A hotel with no usable
picture shows its initial. "Refresh picture" on a hotel row tries again; `lodging_housekeeping`
also tries any hotel that was never tried.

- Needs Pillow (`uv add pillow`, also in `requirements.txt`). No browser and no outside service.
- The picture is fetched in the background after the request, so adding a hotel is not slowed.
- Only organisers and the people in the event's room can see it (`/lodging/<id>/picture/`).
- The organiser types the URL, so the server refuses to fetch anything internal: only http(s)
  on ports 80 and 443, every redirect is re-checked, and the connection itself is checked after
  it is made, so private, loopback and link-local addresses (including cloud metadata) are
  refused. Pages are read up to 512 KB, images up to 3 MB and 30 megapixels; the stored image is
  re-encoded, so no metadata or hostile file is kept.
- Some sites will not give one: bot checks (Booking.com answers with a challenge page), pages
  that publish no preview, or a preview address that is itself broken.

## Policy and price
- **Policy.** Marvin cannot check the travel policy. The organiser ticks "meets the travel
  policy" for each hotel they vouch for (or uses "Meets policy" on its row later). Only ticked
  hotels are shown to travellers: in the room, the poll, the suggested range, the dashboard
  and request cards, and the hotel's picture. The group chat cannot be opened until at least
  one hotel that is still in play (not declined or removed) is ticked. Ticking and unticking
  are written to the audit log. The room's welcome message says the hotels meet the policy, so
  that tick is the organiser's word.
- **Price.** The organiser gives one price per night that they have checked, not a range. The
  email asks the hotel to confirm it, and the hotel's answer page starts from it. The hotel
  answers with its own pricing, a rate and optionally an upper rate if rooms vary, and that
  answer is what travellers see and what the suggested range is built from.

## Housekeeping timer
`marvin-housekeeping.service` (a one-shot job) and `marvin-housekeeping.timer` (every hour, on
the hour) sit next to `marvin-web.service` and use the same user, folder and settings. On the
server:

    sudo cp marvin-web.service marvin-housekeeping.service marvin-housekeeping.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now marvin-housekeeping.timer
    systemctl list-timers marvin-housekeeping.timer      # when it next runs
    sudo systemctl start marvin-housekeeping.service     # run it once now
    journalctl -u marvin-housekeeping.service            # what it did ("1 reminded, 0 ...")

Only the timer is enabled; the service is started by it. Running it again is always safe.

**Needs Redis for live notices.** The job is a separate process from the web server. With
`REDIS_URL` set (see "Redis" below) a hold warning or "no reply" notice it posts is pushed
live to people who have the room open. Without it, the in-memory channel layer is not shared
between processes: the notice is saved and shows in the log, but without a toast, the next
time someone opens or reloads the room. Emails and pictures work either way.

## Redis
The chat's live messages travel through Redis, so the web server, the housekeeping job and
any number of workers all reach the same rooms.

- Run Redis (or Valkey) on the **same server as Marvin**, bound to `127.0.0.1` only (or a Unix
  socket), with a password. Never expose it to the internet. The data is throwaway (messages
  in transit; the chat log is in the database), so persistence can be off.
- Set it in `.env`: `REDIS_URL=redis://:yourpassword@127.0.0.1:6379/0`
  (`rediss://` for TLS, `unix:///run/redis/redis.sock?db=0` for a socket).
- Marvin's keys use the prefix `marvin`, so a shared Redis server does not mix them up with
  another app's.
- Leave `REDIS_URL` empty in development: the chat then works inside one process, which is all
  a single `runserver` needs. Redis is never required to run or test Marvin.
- When Marvin starts serving (`runserver`, uvicorn, daphne; not for `manage.py test` or other
  commands) it logs one line if Redis is not in use, and never stops because of it:
  - no `REDIS_URL` and nothing on 127.0.0.1:6379: `A local Redis server was not found. Some
    functions are degraded: ...` (what is degraded: live housekeeping notices, and more than
    one worker);
  - no `REDIS_URL` but something listening on 6379: it says Redis is running but not used;
  - `REDIS_URL` set but Redis does not answer: it names the host and port (never the password)
    and says the chat cannot deliver messages until it does.
  It appears on the console, and in `journalctl -u marvin-web` on the server. Production
  should show none of these.
- **`REDIS_REQUIRED`** (default false, set it to `true` in production). Then Marvin refuses to
  start, instead of only warning, if `REDIS_URL` is empty (this also fails `manage.py check`,
  so `deploy.sh` stops before restarting anything) or if Redis does not answer when the server
  starts (the service exits, and `deploy.sh` reports that the site did not come back). Redis
  going down later is not a start-up problem: pages reconnect once it is back. systemd keeps
  retrying every few seconds while Redis is down, which is what you want.
- Restarting Redis drops live connections for a moment; pages reconnect by themselves and
  nothing that was saved is lost.
- With `REDIS_URL` set, the "one worker only" rule goes away. `marvin-web.service` still starts
  one, until you have measured that you need more.
- Check it from the server: `redis-cli -a yourpassword ping` should answer `PONG`, and
  `journalctl -u marvin-web` shows connection errors if the URL or password is wrong.
