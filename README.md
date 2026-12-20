# rtmp-streaming
Streaming to a local network from OBS using NGINX-RTMP. No viewer or publisher
credentials are required.

- **Streaming (OBS):** use the existing stream name as the stream key (for example `test`).
- **Watching (browser):** player pages, HLS video, dashboard, API, CSV exports
  and WebSocket updates on port `8080` are accessible without signing in.
- **Watching (direct RTMP):** playback on port `1935` is unchanged.

## Setup

1. Start or rebuild the container:
   ```sh
   docker compose up --build -d
   ```
   No password file, `stream.env`, or credential environment variables are needed.
   Existing credential files can be left in place; they are no longer used.
2. In OBS, use `rtmp://<host-ip>:1935/live` as the server and your existing
   stream name as the stream key (for example `test`).
3. Open `http://<host-ip>:8080/` (fixed stream), `/player.html` (stream
   selection) or `/m.html` (monitoring dashboard). Refreshing or navigating to
   another page does not require login.

Stop the service with:

```sh
docker compose down
```

## Ports

- `1935`: RTMP publishing and direct playback.
- `8080`: public web pages, HLS, dashboard, `/api` and `/ws`.

The Python API listens on `127.0.0.1:8000` inside the container. Nginx serves
media through internal locations while Python records anonymous viewing
activity. Stream monitoring uses a separate loopback-only statistics and RTMP
notification listener on port `8090`; neither internal port is published.

Direct playback: `rtmp://<host-ip>:1935/live/<name>`.

> Anyone who can reach the exposed ports can watch or publish streams and
> access the dashboard, connection history (including LAN IPs and historical
> account names), reports and CSV exports. Use this configuration only on a
> trusted network unless you intentionally want to expose all of that data.

## LAN monitoring, history and reports

The monitoring features and stable player dropdown remain available without a
login. The original implementation plan is in
[docs/monitoring-plan.md](docs/monitoring-plan.md).

Open `http://<host-ip>:8080/m.html`.
The dashboard has three views:

- **Live overview:** broadcasters, browser/direct-RTMP viewers, distinct LAN IPs,
  current streams/quality, RTMP bandwidth, recent events and sampled traffic history.
- **Connection log:** persistent sessions or individual connect/disconnect events,
  filtered by local dates, exact stream name, LAN IP and role. Session history also
  supports active/ended filtering and pagination.
- **Reports:** sessions overlapping the selected dates, distinct IPs, combined
  connection time, peak concurrency, and breakdowns by role, stream and IP. The
  stream/IP breakdowns show the top 100; CSV export includes all matching sessions.

These views switch in-page. Refreshing the browser is unrestricted. Visiting the
dashboard does not itself count as watching video.

### What is recorded

Each session records role, application/stream, Nginx-observed LAN IP, UTC
start/last-seen/end times and observation source. Existing account names remain
in historical records; new HLS sessions have no username. The database and CSV
schema are unchanged. The browser displays times in its local timezone. CSV
timestamps are UTC ISO 8601. Multiple sessions may share one IP; IP counts
identify endpoints, not people. Anonymous browser IDs are hashed in SQLite.

RTMP publish/play callbacks record connection boundaries. Polling every two
seconds recovers missed callbacks and confirms missing clients over a six-second
grace period. Failed/malformed polls retain last-known state and mark it stale.
Only a publisher makes a stream active; viewers waiting for a publisher do not.

HLS is a sequence of HTTP requests, so it has no reliable TCP-style disconnect
event. Existing media requests establish/touch a browser session; missing files
do not count. Thirty seconds without media activity ends the session at its last
persisted observation. Touches are throttled to five seconds. Browser pages set
an optional anonymous tracking cookie so refresh/navigation does not split an
active viewing session and different browsers on the same IP can be distinguished.
Clients that do not accept cookies (including direct HLS players) are grouped
by IP and stream and can access every resource. The cookie never controls access.
Media observations use a bounded queue drained within the monitoring cycle, so
database writes do not hold up media responses. Inferred durations show **≈**,
and events include the reason/estimation flag. Pause, buffering, closing the
page and abrupt network loss can affect inferred browser durations; inactivity
now determines browser session endings rather than refresh/logout.

Monitor restarts close old database sessions at their last observation with the
`monitor_restart` reason. History begins when monitoring is deployed. Connections
that begin and end entirely during a monitoring outage cannot be reconstructed.
Nginx callbacks fail open if monitoring is unavailable; they do not add RTMP
authentication or disable direct playback.

Bandwidth measurements are **RTMP-only** and exclude HLS HTTP egress. Metrics are
sampled every 30 seconds and displayed in five-minute buckets; they are not used
to calculate report peak concurrency. Session/event history is retained, while
metric samples are kept for 30 days.

### LAN IP fidelity and deployment

Nginx overwrites forwarded-IP headers with the actual client address, and callback
routes are reachable only through its loopback listener. Do not publish port 8000
or 8090. SQLite and RTMP statistics use a single Python worker and a single Nginx
worker; this is intentional for the LAN deployment.

The network must preserve source IPs. Docker Desktop, NAT or another proxy may
make devices appear under a gateway IP; application code cannot recover an
original TCP source address that the network has discarded. Verify two real LAN
devices appear with distinct expected addresses on the target host before relying
on per-IP reports. Do not trust arbitrary client-supplied forwarded-IP headers.

On the deployment host, check out the updated code, then:

```sh
docker compose build
docker compose run --rm --no-deps --entrypoint nginx streaming -t
docker compose up -d
```

SQLite lives at `/var/lib/stream-monitor/monitoring.sqlite3` on the named
`monitoring_data` Docker volume. Container rebuilds/restarts and `docker compose
down` retain that volume. `docker compose down -v` deletes it and its history.
Keep the volume on a local disk, not a network filesystem.

Use SQLite's online backup API rather than copying a live database file without
its WAL. For example:

```sh
docker compose exec -T streaming python3 - <<'PY'
import sqlite3
source = sqlite3.connect('/var/lib/stream-monitor/monitoring.sqlite3')
target = sqlite3.connect('/var/lib/stream-monitor/monitoring-backup.sqlite3')
source.backup(target)
target.close()
source.close()
PY
docker cp streaming:/var/lib/stream-monitor/monitoring-backup.sqlite3 ./monitoring-backup.sqlite3
```

### API and checks

`/api/monitoring/dashboard`, `/sessions`, `/events`, `/reports` and `/sessions.csv`
are public under the `/api/monitoring` prefix. History
and report filters are `start`/`end` (ISO 8601 with UTC offset), `stream`, `ip` and
`role` (`publisher`, `rtmp_viewer`, `hls_viewer`). Sessions additionally accept
`status=active|ended`. Paginated endpoints accept `limit` (1–200) and `offset`.
Date intervals are half-open; the UI converts its inclusive local end date.
Report connection time is clipped to the interval; CSV exports full session
durations and an estimation flag. CSV exports escape spreadsheet formulas.

Install the application dependencies plus `httpx`, then run these checks without
starting Nginx, OBS or a streaming listener:

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_player_dropdown.test.cjs tests/test_monitor_ui.test.cjs
```

An optional DOM smoke test exercises all three views, API response rendering,
filters, CSV actions, empty/error/recovery states and safe rendering of stream
names. It generates fixtures through a temporary SQLite database and starts no
service. Install its test-only dependency outside the repository:

```sh
npm --cache /tmp/stream-monitor-npm-cache install --prefix /tmp/stream-monitor-ui-check --no-audit --no-fund jsdom
NODE_PATH=/tmp/stream-monitor-ui-check/node_modules node tests/monitor_dom_smoke.cjs
```

Before deployment, run the image's native Nginx configuration check shown above
and verify actual browser playback and IP fidelity on the LAN host. Configuration
parsing and DOM tests do not substitute for those deployment checks.
