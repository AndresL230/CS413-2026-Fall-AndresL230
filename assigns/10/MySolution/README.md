# LAMBDA-studio with Accounts and Durable Storage (Assign10)

LAMBDA-studio is a browser studio for writing LAMBDA programs, saving them,
and running test collections against the Assign07 LAMBDA3 service. Assign10
adds accounts with password sign-in, server-side sessions, CSRF protection,
per-account ownership of every record, and a SQLite database that survives
restarts and crashes.

One Python process serves everything from one origin,
**<http://127.0.0.1:8000>**:

| Path | What it is | Access |
| --- | --- | --- |
| `/`, `/signin`, `/register`, `/studio/...` | Studio page, sign-in and registration pages, static assets | Public |
| `/api/v1/...` | REST API: health, authentication, programs, collections, cases | Mostly signed in; see [Endpoints](#endpoints) |
| `POST /rpc` | The Assign07 LAMBDA3 JSON-RPC service, mounted unchanged | Public, no session, never touches account or library data |

There is no proxy and no second server. The library service stores LAMBDA
source and expected outcomes but never runs them. The studio runs test cases
by sending each saved source snapshot to `POST /rpc`.

The same process is also served publicly at **<https://lambda.andresl.dev>**
through a Cloudflare tunnel from a Daytona cloud sandbox, until 2026-12-21;
the student's PC does not need to be on. See
[Public deployment](#public-deployment) for how it is served, who can
register, backups and the outside checks. The project video (about 33
minutes) is on YouTube at <https://youtu.be/KnAExrjediw>, and also plays at
<https://lambda.andresl.dev/presentation>.

## Documents

| File | Contents |
| --- | --- |
| [`API.md`](API.md) | The contract: routes, cookies, CSRF, errors, limits, examples |
| [`openapi.yaml`](openapi.yaml) | OpenAPI 3.1 description of every REST route |
| [`Assig07/RPC.md`](Assig07/RPC.md) | The `/rpc` JSON-RPC contract and its limits |
| [`EXPLANATION.md`](EXPLANATION.md) | Project explanation, including the architecture diagram |
| [`TESTING.md`](TESTING.md) | Requirement-to-test mapping and observed results |
| [`AI-TRANSCRIPT.md`](AI-TRANSCRIPT.md) | How AI was used and what was reviewed |
| [`deploy/`](deploy/) | Public deployment: `run-public.sh`, `keep-running.sh` (restarts it), the tunnel config template, `public_check.py` |

## Public deployment

**URL: <https://lambda.andresl.dev>**

The app runs in a **Daytona sandbox** (a cloud Linux container: Debian 13,
Python 3.14.10, 1 vCPU, 1 GiB memory, 3 GiB disk, region `us`) named
`lambda-studio`, and is published through a Cloudflare named tunnel. It
moved there from the student's PC on 2026-12-14 at 07:16 UTC so that it
stays up through the review window, **until 2026-12-21**, without the PC
being on.

- The sandbox was created with **auto-stop and auto-pause off**, **auto-delete
  off** and **no time-to-live**, so Daytona never stops or deletes it on its
  own. Auto-archive cannot be turned off; it is set to Daytona's maximum (30
  days) and only applies to a sandbox that is already stopped.
- `deploy/keep-running.sh` supervises `deploy/run-public.sh` and **restarts
  it within seconds if it exits** (a crash of the app, the tunnel or the
  backup loop). Tested: after a `kill -9` of the app the site was back in
  about 11 seconds (TESTING.md, "Public deployment checks").
- There is still no uptime guarantee. If Daytona itself restarts the
  sandbox (host maintenance, or someone stops and starts it), every process
  in it ends and nothing starts them again automatically; the deployment
  then has to be started by hand (see [Start and stop](#start-and-stop)).
  If the page shows a Cloudflare error page (502 or 530, "tunnel" or
  "origin" errors), that is what happened; try again later.

### How it is served

```
browser ──HTTPS──> Cloudflare edge ──named tunnel──> cloudflared (in the sandbox) ──HTTP──> waitress, 127.0.0.1:8000
                   TLS ends here     outbound-only connection,                     loopback only, inside the sandbox
                                     opened by the sandbox (HTTP/2 over TCP 7844)
```

- **TLS** is handled by Cloudflare's edge certificate for
  `lambda.andresl.dev`. Between the edge and the sandbox, traffic runs inside
  the tunnel's own encrypted connection. The last hop, cloudflared to the
  app, is plain HTTP over loopback inside the sandbox.
- **HTTP/2, not QUIC.** The sandbox's network blocks outbound UDP, so
  cloudflared's default QUIC transport cannot connect. The sandbox's tunnel
  config sets `protocol: http2` (TCP port 7844), and the edge connections
  register over HTTP/2.
- **No inbound ports are opened.** cloudflared opens outbound connections
  to Cloudflare, and requests come back over them. The sandbox's IP address
  is not published: `lambda.andresl.dev` is a proxied CNAME to the tunnel
  (`<UUID>.cfargotunnel.com`).
- **The app is reachable only through the tunnel.** It binds to `127.0.0.1`
  inside the sandbox. The sandbox was created without `--public`, so
  Daytona's own preview URLs need the owner's Daytona credentials.
- **waitress** serves the app: a production WSGI server with a pool of 8
  worker threads, no debugger and no reloader. Werkzeug's development server
  is not used anywhere, locally or in public.

### Security settings in production

The public deployment runs the same code with the same checks as a local
run. `deploy/run-public.sh` sets only these variables:

| Variable | Value | Why |
| --- | --- | --- |
| `STUDIO_HOST` | `127.0.0.1` | Only cloudflared, in the same sandbox, connects to the app |
| `STUDIO_PORT` | `8000` | Must match `service:` in the tunnel config |
| `STUDIO_SECURE_COOKIES` | `1` | HTTPS mode: `__Host-` cookie names and `Secure` |
| `STUDIO_ALLOWED_ORIGINS` | `https://lambda.andresl.dev` | The one exact origin accepted on unsafe requests |
| `STUDIO_DB_PATH` | `~/lambda-studio/data/studio.sqlite3` | Database outside the repository |
| `STUDIO_CLIENT_IP_HEADER` | `CF-Connecting-IP` | Per-visitor throttling (below) |

- **Cookies:** `__Host-session` (`Secure; HttpOnly; SameSite=Strict;
  Path=/`, no `Domain`, no expiry date) and `__Host-csrf` (the same, plus
  `Max-Age=900`). Browsers accept a `__Host-` cookie only with `Secure`,
  `Path=/` and no `Domain`, so no other subdomain of `andresl.dev` can set or
  overwrite them.
- **Origin:** every unsafe request must carry
  `Origin: https://lambda.andresl.dev` exactly. The loopback origins are not
  accepted in this mode.
- **Unchanged from local use:** Argon2id (19 MiB, 2 iterations, 1 lane) with
  the 15-character minimum and the blocklist; server-side sessions (30 min
  idle, 12 h absolute, in memory); a synchronizer CSRF token plus the Origin
  check on every unsafe request; throttling of registration, sign-in and
  password change; and per-account ownership, with the same `404` for
  another account's record as for an unknown ID.
- **Why `CF-Connecting-IP`:** every request reaches the app from cloudflared
  on `127.0.0.1`. Without this setting all visitors would share one client
  address, so one visitor's failed sign-ins or registrations would block
  them for everyone (the client-address limits are 20 failed sign-ins and 10
  registrations, counted over all visitors together). Cloudflare's edge sets `CF-Connecting-IP` to the visitor's
  address and replaces any value the visitor sent. With
  `STUDIO_CLIENT_IP_HEADER=CF-Connecting-IP` each visitor gets their own
  throttle keys again. The app uses the header only when the TCP peer is a
  loopback address and the value is a single valid IP address; otherwise it
  uses the peer address. The app binds to `127.0.0.1`, so cloudflared is the
  only intended local client.

### One-time setup

The tunnel was created once, on the student's PC (where `cloudflared
tunnel login` could open a browser); the sandbox only runs it.

`andresl.dev` already uses Cloudflare's nameservers. `lambda.andresl.dev`
has no DNS record until the `route dns` step creates one (a proxied CNAME to
the tunnel).

```bash
sudo pacman -S cloudflared
cloudflared tunnel login                    # browser sign-in; writes ~/.cloudflared/cert.pem
cloudflared tunnel create lambda-studio     # prints the tunnel UUID; writes ~/.cloudflared/<UUID>.json
cloudflared tunnel route dns lambda-studio lambda.andresl.dev
```

Then the tunnel config, which lives outside the repository:

```bash
cp deploy/cloudflared-tunnel.example.yml ~/.cloudflared/lambda-studio.yml
chmod 600 ~/.cloudflared/lambda-studio.yml ~/.cloudflared/cert.pem ~/.cloudflared/*.json
cloudflared tunnel list                     # shows the UUID again if needed
```

Edit `~/.cloudflared/lambda-studio.yml`: put the UUID in `tunnel:`, and set
`credentials-file:` to the full path of `~/.cloudflared/<UUID>.json` (for
example `/home/andre/.cloudflared/<UUID>.json`). Leave the ingress rules as
they are: only `lambda.andresl.dev` goes to `http://127.0.0.1:8000`, and
anything else gets a `404` from cloudflared. To check the file:

```bash
cloudflared tunnel --config ~/.cloudflared/lambda-studio.yml ingress validate
```

### The Daytona sandbox

Done once from the PC with the Daytona CLI (`daytona-v0`, v0.240.0, logged
in with `daytona-v0 login`):

```bash
daytona-v0 create --name lambda-studio --snapshot daytona-small --target us \
  --auto-stop 0 --auto-archive 0 --auto-delete -1 --ttl 0
daytona-v0 info lambda-studio -f json   # autoStopInterval 0, autoPauseInterval 0,
                                        # autoDeleteInterval -1, autoArchiveInterval 43200
```

(`--auto-pause` cannot be given together with `--auto-stop`; it came out as
`0` on this container sandbox.) Then, inside the sandbox (`daytona-v0 exec
lambda-studio -- bash -c '...'`, or `daytona-v0 ssh lambda-studio`):

```bash
git clone https://github.com/AndresL230/CS413-2026-Fall-AndresL230.git ~/cs413
cd ~/cs413/assigns/10/MySolution
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/download/2026.11.2/cloudflared-linux-amd64
chmod 755 ~/.local/bin/cloudflared
```

**Tunnel credentials** were copied from the PC into the sandbox's
`~/.cloudflared/` (directory `0700`, files `0600`), outside the clone, by
piping them base64-encoded through `daytona-v0 exec`; they were never
written into the repository. Only two files were copied:
`<UUID>.json` and a sandbox version of `lambda-studio.yml`
(`credentials-file: /home/daytona/.cloudflared/<UUID>.json`, plus
`protocol: http2`). `cert.pem` stays on the PC: running a tunnel does not
need it.

**The database** was moved with the admin CLI: the PC deployment was
stopped first (so nothing could change after the backup), a backup was
taken on the PC, copied in, checked by SHA-256, restored in the sandbox and
checked:

```bash
# on the PC
.venv/bin/python -m studio_db.admin backup --db ~/lambda-studio/data/studio.sqlite3 --dir ~/lambda-studio/backups
# in the sandbox
.venv/bin/python -m studio_db.admin init    --db ~/lambda-studio/data/studio.sqlite3
.venv/bin/python -m studio_db.admin restore --db ~/lambda-studio/data/studio.sqlite3 --yes <copied backup>
.venv/bin/python -m studio_db.admin check   --db ~/lambda-studio/data/studio.sqlite3    # result: OK
```

The restored database had the same counts as the PC's (4 accounts, 1
program) and passed `check`. The copied backup is kept in the sandbox as
`~/lambda-studio/backups/migrated-from-pc-<UTC time>.sqlite3`. The PC's
copy in `~/lambda-studio/` is no longer served and is stale from that
moment on.

### Start and stop

In the sandbox the deployment runs under the supervisor, detached from any
terminal. From the PC:

```bash
# start (if it is not running, e.g. after Daytona restarted the sandbox)
daytona-v0 exec lambda-studio -- bash -c 'cd ~/cs413 && setsid nohup assigns/10/MySolution/deploy/keep-running.sh >/dev/null 2>&1 </dev/null &'
# status
daytona-v0 exec lambda-studio -- bash -c 'pgrep -af "keep-running|run-public|server.py|cloudflared"; tail -5 ~/lambda-studio/logs/supervisor.log'
# restart the deployment (the supervisor starts it again within seconds)
daytona-v0 exec lambda-studio -- pkill -TERM -f deploy/run-public.sh
# stop everything (supervisor, app, tunnel, backup loop)
daytona-v0 exec lambda-studio -- pkill -TERM -f deploy/keep-running.sh
```

(The CLI call that starts it may not return, because the CLI waits on the
detached process's output; the deployment keeps running after the call is
interrupted.) Check with `cloudflared tunnel info lambda-studio` on the PC
that exactly **one** connector serves the tunnel; never start
`run-public.sh` on the PC while the sandbox serves it, or two copies with two
different databases would answer at random.

`deploy/run-public.sh` itself can also be run by hand in a terminal, as it
was on the PC; stop it with **Ctrl+C** and it prints `stopped`. In order,
the script:

1. checks that cloudflared, curl, the tunnel config and the virtual
   environment (with waitress) are there, and that nothing else is
   listening on port 8000;
2. creates `~/lambda-studio/data`, `backups` and `logs` (mode `0700`);
3. creates the database if it does not exist, then runs `admin check` and
   refuses to start if the check fails;
4. starts `server.py` (waitress on `127.0.0.1:8000`) and waits until
   `/api/v1/health` answers;
5. starts `cloudflared tunnel run` with `~/.cloudflared/lambda-studio.yml`;
6. starts the backup loop.

If any of the three processes exits, the script stops the other two and
exits, so a half-running deployment does not stay up. Ctrl+C stops all of
them: the backup loop, then the tunnel, then the app.

`deploy/keep-running.sh` runs `run-public.sh` in its own process group.
When `run-public.sh` exits for any reason, the supervisor stops whatever is
left of that process group, logs the exit, and starts it again after 5
seconds; repeated quick failures back off 5, 10, 20, 40 and then 60
seconds, and a run that lasted 10 minutes resets the delay.

Logs, appended on every run, in `~/lambda-studio/logs/` (mode `0700`):

| File | Contents |
| --- | --- |
| `app.log` | The app and waitress: startup settings, errors. Never passwords, session IDs, CSRF tokens or request bodies. |
| `tunnel.log` | cloudflared: connections to the edge, reconnects |
| `backup.log` | One line per backup: `backup ok` or `BACKUP FAILED` |
| `supervisor.log` | `keep-running.sh`: each start of `run-public.sh`, its exit status and the restart delay |
| `run-public.log` | `run-public.sh`'s own progress lines |

There is no systemd in the sandbox, and nothing starts the supervisor when
the sandbox boots, so a restart of the sandbox itself (not of the app) needs
the start command above.

### Database location

`/home/daytona/lambda-studio/data/studio.sqlite3` in the sandbox (directory
`0700`, file `0600`, with its `-wal` and `-shm` files next to it while the
app runs). It is outside the clone and outside any temporary directory, so
it survives restarts of the app, of the supervisor and of the sandbox
(stopping a Daytona sandbox keeps its filesystem); `git pull`, a new clone or
a cleared `/tmp` do not touch it. **Deleting the sandbox deletes it**, so
copy a backup off first (below).

### Backups

`run-public.sh` makes a backup **at every start, then every 6 hours while it
runs**, into `~/lambda-studio/backups/studio-<UTC time>.sqlite3` (file
`0600`, directory `0700`), and keeps the **newest 28** (about a week),
deleting older ones. The backup uses SQLite's online backup API, so it is
safe while the app serves requests. A manual backup at any time:

```bash
.venv/bin/python -m studio_db.admin backup --db ~/lambda-studio/data/studio.sqlite3 --dir ~/lambda-studio/backups
```

A manual backup made into that directory counts toward the 28. To keep one
out of the rotation, write it elsewhere with `--out FILE`.

**No backups are taken while the script is stopped.** All automatic
backups are in the same sandbox as the database, so losing the sandbox
would take both. From time to time, copy the newest backup out of the
sandbox to **private** storage that only you can read. From the PC (compare
the two SHA-256 sums before trusting the copy):

```bash
F=$(daytona-v0 exec lambda-studio -- bash -c 'ls -1t ~/lambda-studio/backups/studio-*.sqlite3 | head -1' | tr -d '\r\n ')
mkdir -p -m 700 ~/lambda-studio/from-sandbox
daytona-v0 exec lambda-studio -- base64 -w0 "$F" | tr -d '\r\n ' | base64 -d > ~/lambda-studio/from-sandbox/"$(basename "$F")"
daytona-v0 exec lambda-studio -- sha256sum "$F"; sha256sum ~/lambda-studio/from-sandbox/"$(basename "$F")"
```

Never put a backup
on public or shared storage, and never commit one to git: a backup holds every
account's Argon2id verifier, and verifiers allow offline password guessing
(see [Handling backups](#handling-backups)).

### Restore

In the sandbox (`daytona-v0 ssh lambda-studio`, then from
`~/cs413/assigns/10/MySolution`):

```bash
# 1. stop the supervisor and the deployment
pkill -TERM -f deploy/keep-running.sh
# 2. pick a backup and restore it
ls -1 ~/lambda-studio/backups/
.venv/bin/python -m studio_db.admin restore --db ~/lambda-studio/data/studio.sqlite3 ~/lambda-studio/backups/studio-<UTC time>.sqlite3 --yes
# 3. start again (detached, under the supervisor)
cd ~/cs413 && setsid nohup assigns/10/MySolution/deploy/keep-running.sh >/dev/null 2>&1 </dev/null &
```

Always pass `--db ~/lambda-studio/data/studio.sqlite3`: without it,
`restore` targets the local development database in `data/`. `restore`
validates the backup first, refuses while the app still has the database
open, and keeps a safety copy of the replaced database as
`~/lambda-studio/data/studio.sqlite3.pre-restore-<UTC time>` (mode `0600`;
delete these copies by hand once they are not needed). Details:
[Restore](#restore-1).

After a restore **everyone must sign in again**: sessions are only in the
app's memory and ended when it stopped. Changes made after the backup are
lost, and a password changed after the backup reverts to the older one.

### Secrets kept out of git

- **Tunnel credentials** stay in `~/.cloudflared/`, outside the repository:
  `cert.pem` (written by `tunnel login`; it can create and delete tunnels
  and DNS records in the zone; on the PC only) and `<UUID>.json` (anyone
  holding it can run this tunnel and serve `lambda.andresl.dev`; on the PC
  and in the sandbox). The real config `~/.cloudflared/lambda-studio.yml`
  holds only the UUID, a file path and the protocol, and stays there too.
  Only the template `deploy/cloudflared-tunnel.example.yml` is in git.
  Daytona, as the host, can technically read the sandbox's files, so the
  `<UUID>.json` there is trusted to Daytona until the sandbox is deleted
  and the tunnel is deleted or its credentials rotated.
- **`.gitignore`** catches these files if one is ever copied into the
  repository by mistake: `*.pem`, `cert.json`, `.env`, `.env.*`,
  `.cloudflared/`, `deploy/*.json`, `*-credentials.json`, and `deploy/*.yml` /
  `deploy/*.yaml` except `deploy/*.example.yml`. Check with, for example,
  `git check-ignore -v deploy/lambda-studio.yml cert.pem`.
- **The app has no secrets to leak.** It has no signing key or API key, and
  its settings are environment variables, none of them secret. The static
  JavaScript sent to browsers holds no secrets. Session IDs travel only in
  the `HttpOnly` cookie and CSRF tokens only in JSON bodies and the
  `X-CSRF-Token` header, never in URLs. Passwords, session IDs and tokens are
  never logged.
- **Deployment data** (database, backups, logs) is in `~/lambda-studio/`
  in the sandbox, outside the clone.

### Cost and shutting down after 2026-12-21

Daytona bills a running sandbox per minute for CPU and memory; storage up
to 5 GiB is free. At the listed rates at the time ($0.0504 per vCPU-hour,
$0.0162 per GiB-hour of memory), 1 vCPU and 1 GiB is about **$0.067 an
hour, roughly $1.60 a day**, so about **$12** from 2026-12-14 to the end of
2026-12-21. A stopped sandbox is not billed for CPU or memory.

After the review window, from the PC:

```bash
# 1. keep a final backup (the copy command under Backups), then
daytona-v0 delete lambda-studio          # ends billing; deletes the database, backups and the copied credentials
cloudflared tunnel cleanup lambda-studio # drop stale connections, if any
cloudflared tunnel delete lambda-studio  # the credentials file becomes useless
```

Then remove the `lambda.andresl.dev` CNAME in the Cloudflare dashboard (DNS
for `andresl.dev`), and delete `~/.cloudflared/<UUID>.json` and
`~/.cloudflared/lambda-studio.yml` on the PC.

### Who can register

**Anyone who has the URL can create an account.** There is no invite code,
no email address, no approval step and no identity check. If you create an
account:

- Use a **unique password of at least 15 characters** that you do not use
  anywhere else. A passphrase of several random words, or a password manager,
  works well.
- **Do not put personal information** in your username, programs, test
  collections or descriptions. The operator can read everything stored
  except passwords.
- **There is no password reset.** A forgotten password means a new account.
- **Accounts and data may be deleted** at any time after the course, without
  notice. Do not keep anything here that you need.

### Presentation

The project video (about 33 minutes, unlisted on YouTube):
**<https://youtu.be/KnAExrjediw>**. It also plays at
<https://lambda.andresl.dev/presentation>, which is public and needs no
account, and the **Presentation** link in the studio header opens it in a
popup. The video URL is set in one place, `PRESENTATION_URL` in
`studio/static/site-config.js`.

The slides used in the video are in
[`LAMBDA-studio-Assign10-presentation.pdf`](LAMBDA-studio-Assign10-presentation.pdf).

### Outside checks

`deploy/public_check.py` runs the outside checks against the public URL,
from any machine with Python 3.12 or later. It uses only the standard
library, so the virtual environment is not needed:

```bash
python3 deploy/public_check.py https://lambda.andresl.dev             # full run
python3 deploy/public_check.py https://lambda.andresl.dev --cleanup   # also deletes its test program
```

It prints one `PASS`, `FAIL` or `SKIP` line per check, with the HTTP status
codes, and exits non-zero if any check failed. It checks: TLS and the
certificate (verified), `/`, `/signin` and `/presentation` served as HTML over
HTTPS, health, registration and sign-in of two new accounts and the exact
cookie names and attributes, creating, reading and listing a program, `401`
without a session, the identical `404` for another account's program and for
an unknown ID, `403` for a wrong token, no token, a foreign `Origin` and no
`Origin` (with nothing created), and sign-out.

It takes no credentials. Each run makes two throwaway accounts named
`chk_<random hex>` with random passwords (`secrets.token_urlsafe`), and it
never prints a password, session ID, CSRF token or cookie value, only cookie
names and flags. There is no account-deletion endpoint, so the `chk_`
accounts remain; the prefix makes them easy to recognise. Registration is
throttled to 10 per address per 15 minutes and each run registers 2, so run
it at most about 4 times in 15 minutes.

**Persistence across a restart** takes two phases with a restart between:

```bash
python3 deploy/public_check.py https://lambda.andresl.dev --save-state
#   restart the deployment; in the sandbox the supervisor restarts it, e.g.
#   daytona-v0 exec lambda-studio -- pkill -TERM -f deploy/run-public.sh
python3 deploy/public_check.py https://lambda.andresl.dev --after-restart
```

`--save-state` runs the full check, keeps account A signed in and keeps its
program, then writes `~/lambda-studio/check-state.json` (mode `0600`; another
path can follow the flag, but it must be outside the repository). This file
is the one exception to "no credentials written": it holds A's password and
old session cookie so that phase 2 can sign in again. Only its path is
printed. `--after-restart` checks that A's old session cookie now gets `401`
(sessions end on every restart), signs in again, checks that the program is
still there with the same revision and source, deletes it and removes the
state file.

For a local trial run of the script itself, start the app the way the
deployment does but on a free port over plain HTTP, and add `--allow-http`,
which relaxes the HTTPS, `Secure` and `__Host-` checks for that test only:

```bash
STUDIO_PORT=8765 STUDIO_DB_PATH=/tmp/chk/studio.sqlite3 STUDIO_SECURE_COOKIES=0 \
  STUDIO_ALLOWED_ORIGINS=http://127.0.0.1:8765 .venv/bin/python server.py
python3 deploy/public_check.py http://127.0.0.1:8765 --allow-http --cleanup
```

The results of the checks against the public URL are recorded in
[`TESTING.md`](TESTING.md).

## Architecture

The architecture diagram and a walkthrough of each component are in
[`EXPLANATION.md`](EXPLANATION.md). In short:

- The **browser studio** (`studio/static/`) talks to the server only through
  two adapters. `auth.js` owns sign-in state and the CSRF token. `storage.js`
  owns every library REST call. `lambda3.js` sends sources to `/rpc`.
- **`studio_db/routes.py`** is the one Flask app. For each API request it
  checks the session, the `Origin` header and the CSRF token, then calls the
  service with the account ID taken from the session.
- **`studio_auth/`** is the authentication layer: password policy, Argon2id
  hashing, sessions, CSRF contexts, throttling and the Origin check. It does
  no HTTP and no SQL of its own.
- **`studio_db/service.py`** applies the Assign09 rules (revisions,
  uniqueness, capacity, ordered cases), scoped to the signed-in account.
- **`studio_db/sqlite_store.py`** is the storage adapter: one SQLite
  connection per thread, one transaction per mutation.
- **`Assig07/`** is a copy of the Assign07 JSON-RPC service. It imports the
  instructor's `lambda3.py` from `assigns/07/LAMBDA3`.

### Layout

```
MySolution/
  server.py               entry point: python server.py -> http://127.0.0.1:8000/ (waitress)
  requirements.txt        pinned Python dependencies
  studio_auth/
    passwords.py          password policy, NFC, Argon2id hasher (fail closed)
    blocklist.py          blocklist rules; common_passwords.txt is the bundled list
    sessions.py           in-memory sessions and anonymous CSRF contexts
    throttle.py           in-memory throttle with bounded exponential backoff
    origin.py             Origin check
    service.py            AuthService: register, login, logout, me, password change
  studio_db/
    config.py             environment settings and every documented limit
    routes.py             Flask app: pages, /api/v1, auth guards, cookies, /rpc mount
    validation.py         request bodies, query parameters, size limits
    service.py            business rules, scoped to the account
    snapshots.py          list snapshots behind cursors, per account
    store.py              storage interface
    sqlite_store.py       SQLite backend (records and accounts)
    schema.py             schema, connection pragmas, migrations
    admin.py              database CLI: init, check, backup, restore
    logsafety.py          log filter that redacts credentials
    models.py, errors.py  records and the JSON error envelope
  studio/static/          studio pages and JavaScript (no build step)
  Assig07/                Assign07 JSON-RPC service (lambda_rpc/) and its tests
  tests/                  pytest suite and the browser end-to-end script
  deploy/
    run-public.sh         public deployment: app + Cloudflare tunnel + backup loop
    cloudflared-tunnel.example.yml  template for ~/.cloudflared/lambda-studio.yml
    public_check.py       outside checks against the public URL (stdlib only)
  API.md, openapi.yaml    contract
```

## Requirements

| Component | Version |
| --- | --- |
| Python | 3.12 or later. Developed on 3.14.10; the server also starts and answers on 3.12.16 (see below). |
| Flask / Werkzeug | 3.1.3 / 3.1.9 (Werkzeug as Flask's library; its development server is not used) |
| waitress | 3.0.2, the WSGI server that `server.py` runs the app with |
| argon2-cffi | 25.1.0 |
| pytest | 9.2.0 |
| SQLite | the one bundled with Python (WAL mode and `STRICT` tables are used) |
| LAMBDA3 | `assigns/07/LAMBDA3` must exist next to this assignment (see `LAMBDA3_DIR`) |
| Node.js | 18 or later, only for the browser end-to-end test (developed with 22.23.5) |
| Browser | any current browser with ES modules |
| cloudflared | only for the [public deployment](#public-deployment) (`sudo pacman -S cloudflared`) |

All Python dependencies, waitress included, are pinned in
[`requirements.txt`](requirements.txt).

The `/rpc` service imports `lambda3.py` from `../../07/LAMBDA3`, relative to
this `MySolution/` folder. That is the one dependency outside `MySolution/`.
If LAMBDA3 is somewhere else, set `LAMBDA3_DIR` to its directory.

## Setup

From `MySolution/`:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

To use Python 3.12 without making a second virtual environment, prefix any
command with `uv run`:

```bash
uv run --python 3.12 --no-project --with-requirements requirements.txt python server.py
uv run --python 3.12 --no-project --with-requirements requirements.txt python -m pytest -q
```

**For the browser end-to-end test only**, also install the Node dependency
(`playwright-core`, the Playwright driver without a bundled browser) and make
sure a Chromium is available:

```bash
npm ci --prefix tests
# Chromium: either one already in Playwright's cache (~/.cache/ms-playwright),
# or install one there:
npx --prefix tests playwright-core install chromium
# or point to an existing binary:
export CHROMIUM_PATH=/path/to/chrome
```

`.venv/`, `tests/node_modules/`, `data/` and `backups/` are in `.gitignore`.

## Starting the application

```bash
.venv/bin/python server.py
```

Then open **<http://127.0.0.1:8000/>**. Stop the server with Ctrl+C.

`server.py` serves the app with **waitress**, a production WSGI server (8
worker threads, no debugger, no reloader), both locally and in the public
deployment. Ctrl+C or `SIGTERM` stops it cleanly.

On first start the server creates `data/` (mode `0700`) and
`data/studio.sqlite3` (mode `0600`) and applies the schema. Running
`python -m studio_db.admin init` first is optional; it does the same thing.

The log shows the origins it accepts and whether secure cookies are on, and
reminds you that sessions are in memory:

```
INFO lambda_studio: LAMBDA-studio listening on http://127.0.0.1:8000/ (allowed origins: http://127.0.0.1:8000, http://localhost:8000; secure cookies: False)
INFO lambda_studio: sessions are kept in memory: restarting this process signs everyone out
INFO waitress: Serving on http://127.0.0.1:8000
```

Quick check from another terminal:

```bash
curl -s http://127.0.0.1:8000/api/v1/health
# {"status": "ok", "version": "1.1"}
```

### First run

1. Open <http://127.0.0.1:8000/>. Without a session the studio sends you to
   **/signin**.
2. Go to **/register** (link on the sign-in page). Pick a username and a
   password of at least 15 characters; a passphrase of several words works
   well. The page shows the same generic message whether or not the username
   was free (see below).
3. Sign in at **/signin** with the same username and password. The studio
   opens with your username in the header.
4. Use the Programs and Collections tabs as in Assign09. Everything you save
   belongs to your account only.

There is no built-in or default account, and no password is stored in the
repository. Every test generates its usernames and passwords at run time
(`secrets.token_urlsafe` in `tests/conftest.py`, `crypto.randomBytes` in the
Node scripts) and uses them only in throwaway databases under a temporary
directory. The only fixed password strings in `tests/` are inputs the policy
must reject (too short, blocklisted, NUL characters, too long).

If the server restarts or your session expires while you have unsaved edits,
the studio keeps the edits, opens a sign-in dialog on the same page, and
retries the save after you sign in again as the same user.

## Accounts and passwords

The full rules are in [`API.md` §5](API.md).

### Usernames

- Surrounding whitespace is trimmed.
- The trimmed username must be 3–32 ASCII letters, digits, `_` or `-`,
  starting with a letter or digit: `^[A-Za-z0-9][A-Za-z0-9_-]{2,31}$`.
- Uniqueness is case-insensitive. The database stores a lowercase key, so
  `Ada`, `ada` and `ADA` are the same account. The spelling given at
  registration is kept for display.
- Every account also gets a user ID, `usr_` + 16 hex digits, which is
  immutable and opaque. Records are owned by the user ID, never by the
  username.

### Passwords

- **Length:** 15 to 256 Unicode code points, counted after NFC
  normalization. A password over 256 code points is rejected before any
  hashing.
- **Normalization:** Unicode NFC is applied before the length check, hashing
  and verification. The password is not trimmed.
- **Characters:** spaces, printable characters and any Unicode are allowed.
  Only NUL and unpaired surrogates are rejected.
- **No composition rules:** no uppercase, digit or symbol is required.
- **Paste and autofill** work on every password field. Password managers are
  encouraged.
- **Blocklist:** a password is rejected with problem `blocklisted` if any of
  these holds:
  1. after NFC and case folding it equals an entry in
     `studio_auth/common_passwords.txt` (368 entries);
  2. after case folding and removing digits, whitespace, punctuation and
     symbols, what is left is made only of these context words: your
     username, `lambda`, `lambda3`, `studio`, `lambdastudio`, `cs413`,
     `password` (so `LambdaStudio2026!!` and `password password 123` are
     both rejected);
  3. it is one character repeated.

  The message tells the user what to do: "too common or too easy to guess
  from your username or this app; use a longer passphrase that does not
  contain your username".

### Generic responses

- **Registration** answers every valid request with the same `202` and the
  same text, whether the account was created or the username was taken:
  "If this username is available, the account was created. Sign in to
  continue." The password is hashed in both cases, so the timing matches as
  well. Validation errors (`400`) depend only on what was typed, never on
  existing accounts. This way registration cannot be used to find out which
  usernames exist. The page tells the user to sign in, and to pick another
  username if sign-in then fails.
- **Sign-in** gives the same `401 invalid_credentials`, "Username or password
  is incorrect.", for an unknown username, a wrong password, a badly formed
  username, or a damaged stored verifier. For an unknown username the server
  runs a dummy Argon2id verification so the timing matches a wrong password.

### Password hashing

Passwords are hashed with **Argon2id** through `argon2-cffi`. The stored
verifier is the library's encoded string, which records the algorithm, the
parameters, the salt and the hash. Defaults: **memory 19,456 KiB (19 MiB),
2 iterations, 1 lane**, the minimum the assignment allows.

Benchmark on the development machine (AMD Ryzen 9 9950X3D, Python 3.14.10,
argon2-cffi 25.1.0). It was measured twice: once while choosing the
parameters, and again (average of 20 hashes and 20 verifications) while
writing this README:

| Parameters | First measurement | Second measurement |
| --- | --- | --- |
| m=19456 KiB, t=2, p=1 (default) | about 12 ms per hash | 12.9 ms per hash, 12.6 ms per verify |
| m=65536 KiB, t=3, p=1 | about 97 ms per hash | 102.8 ms per hash, 104.1 ms per verify |

The default is cheap enough that a sign-in feels instant and waitress's
worker threads are not tied up by a few logins at once. The parameters can be
raised with the `STUDIO_ARGON2_*` variables; values below the spec minimum
are refused at startup.

- Verification uses the library's `verify`. A malformed or unsupported
  stored verifier fails closed: the sign-in gets the normal `401`, and the
  log records only the account ID.
- **Rehash on login, upward only:** after a successful sign-in, if the
  stored verifier is weaker than the current settings (lower time cost, less
  memory, older Argon2 version or type), the server hashes the password again
  and saves it in the same request, keeping the larger of the stored and
  configured value for each cost. Lowering the settings never weakens
  existing verifiers.
- Verifiers are never returned by any endpoint and never logged. Passwords,
  session IDs and CSRF tokens are never logged either; `studio_db/logsafety.py`
  adds a redaction filter as a backstop.

### Password change

`PUT /api/v1/auth/password` needs the current password. On success it
replaces the session ID of the current session, signs out every other session
of the account, and returns a new CSRF token. In the studio, use the
**Change password** button in the header.

## Sessions and cookies

[`API.md` §6](API.md) has the exact cookie strings.

- A session ID is 256 random bits (`secrets.token_urlsafe(32)`). The server
  keeps only its SHA-256 hash, with the account ID, creation time, last
  activity, expiry and a revoked flag.
- **Sessions live in server memory only.** They are never written to the
  database. **Restarting the server signs everyone out.** Saved data is not
  affected; users just sign in again.
- **Lifetimes:** 30 minutes idle and 12 hours absolute, both checked by the
  server on every request. Activity extends the idle timer, never the
  absolute one. A cookie still in the browser does not keep a session alive.
- Sign-in always issues a new session ID and revokes any session sent with
  the request (session-fixation defense). Sign-out revokes the session on the
  server and clears the cookie.

| Cookie | Loopback HTTP name | HTTPS name | Attributes |
| --- | --- | --- | --- |
| Session | `lambda_session` | `__Host-session` | `HttpOnly; SameSite=Strict; Path=/`, no `Domain`, no expiry date; `Secure` in HTTPS mode |
| Anonymous CSRF context (before sign-in) | `lambda_csrf` | `__Host-csrf` | same, plus `Max-Age=900` |

Browser JavaScript cannot read either cookie. The studio never stores the
session ID or the CSRF token in `localStorage`, `sessionStorage` or a
readable cookie; the browser end-to-end test checks this.

### Loopback HTTP and HTTPS

By default the server listens on `127.0.0.1` over plain HTTP. `Secure`
cookies are not reliably sent over plain HTTP (browsers treat `localhost`
differently, and test clients and `curl` do not send them at all), and the
`__Host-` prefix requires `Secure`. So in the default loopback setup the
cookies use the plain names above and no `Secure` attribute. Loopback traffic
never leaves the machine, which is why this narrow exception is acceptable
for local development.

Any other deployment must use HTTPS and set `STUDIO_SECURE_COOKIES=1`. That
switches to `__Host-session` / `__Host-csrf` and adds `Secure`. The server
refuses to start if `STUDIO_HOST` is not a loopback address while
`STUDIO_SECURE_COOKIES` is off:

```
$ STUDIO_HOST=0.0.0.0 .venv/bin/python server.py
configuration error: refusing to start: STUDIO_HOST is not a loopback address and STUDIO_SECURE_COOKIES is off. Serve over HTTPS and set STUDIO_SECURE_COOKIES=1 for any non-loopback deployment.
```

The server cannot see a TLS tunnel or proxy in front of a loopback bind, so
in that case the operator must set `STUDIO_SECURE_COOKIES=1` and add the
public origin to `STUDIO_ALLOWED_ORIGINS` by hand. The public deployment does
exactly this: `deploy/run-public.sh` binds to `127.0.0.1`, sets
`STUDIO_SECURE_COOKIES=1` and allows only `https://lambda.andresl.dev` (see
[Public deployment](#public-deployment)).

## CSRF and Origin

Every unsafe request (`POST`, `PUT`, `PATCH`, `DELETE`) to `/api/v1` must
carry an `Origin` header that exactly matches an allowed origin, and an
`X-CSRF-Token` header holding a synchronizer token kept on the server. The
Origin check runs first; either failure is `403` (`origin_rejected` or
`csrf_failed`). Before sign-in, `GET /api/v1/auth/csrf` creates an anonymous
CSRF context (the `lambda_csrf` cookie) and returns a token for it, which
register and login accept. Sign-in and password change return a new
session-bound token, and the old one stops working. The studio reads the
token only from those JSON responses and keeps it in a JavaScript variable.
`SameSite=Strict` is defense in depth, not the main control. The app sends
no CORS headers because it never needs cross-origin requests. Details:
[`API.md` §7](API.md).

## Throttling

Registration, sign-in and password change are rate limited with two keys per
route: **(account, client address)** and **client address** alone. The
account key includes the client address on purpose: failures from an
attacker's address never block the same account for someone at another
address, so nobody can lock another person out. After 5 counted failures on
the account key (20 on the client key for sign-in and password change; for
registration every attempt counts, with limits 5 and 10), the key is blocked
for 30 s, doubling to at most 15 minutes. Blocks always end on their own.
A blocked request gets `429 rate_limited` with `Retry-After`, even with the
right password. Throttle state is in memory and is reset by a restart.

The client address is the direct peer address (`remote_addr`) by default; no
proxy header, `X-Forwarded-For` included, is trusted. If
`STUDIO_CLIENT_IP_HEADER` names a header (the public deployment sets
`CF-Connecting-IP`), the client address comes from that header instead, but
only when the TCP peer is a loopback address and the value is a single valid
IP address. Otherwise the peer address is used. Details and the trade-off:
[`API.md` §9](API.md).

## Configuration

All settings are environment variables, read in `studio_db/config.py`. None
of them is a secret; the application has no signing key. A bad value stops
the server at startup with `configuration error: ...` and exit code 2.

| Variable | Default | Meaning and rules |
| --- | --- | --- |
| `STUDIO_HOST` | `127.0.0.1` | Bind address. A non-loopback address requires `STUDIO_SECURE_COOKIES=1`. |
| `STUDIO_PORT` | `8000` | Port; integer, at least 1 |
| `STUDIO_DB_PATH` | `data/studio.sqlite3` under `MySolution/` (from the code location, not the current directory) | SQLite database file |
| `STUDIO_ALLOWED_ORIGINS` | `http://127.0.0.1:<PORT>,http://localhost:<PORT>` | Comma-separated exact origins. Wildcards, trailing slashes and entries without a scheme are refused. |
| `STUDIO_SECURE_COOKIES` | `0` | `1` = HTTPS mode: `__Host-` cookie names and `Secure`. Accepts `0/1`, `true/false`, `yes/no`, `on/off`. |
| `STUDIO_SESSION_IDLE_SECONDS` | `1800` (30 min) | Idle timeout; at least 1 |
| `STUDIO_SESSION_ABSOLUTE_SECONDS` | `43200` (12 h) | Absolute lifetime; at least 1 |
| `STUDIO_ARGON2_TIME_COST` | `2` | Argon2id iterations; **minimum 2** |
| `STUDIO_ARGON2_MEMORY_KIB` | `19456` (19 MiB) | Argon2id memory in KiB; **minimum 19456** |
| `STUDIO_ARGON2_PARALLELISM` | `1` | Argon2id lanes; at least 1 |
| `STUDIO_CLIENT_IP_HEADER` | empty (off) | Header holding the visitor's address for throttling, e.g. `CF-Connecting-IP` behind a Cloudflare tunnel. Used only when the TCP peer is a loopback address and the value is a single valid IP address; otherwise the peer address is used. Letters, digits and dashes only. Set it only when a local proxy you run (cloudflared) sets that header. |
| `LAMBDA3_DIR` | `../../07/LAMBDA3` relative to `MySolution/` | Directory `lambda3.py` is imported from (read by `Assig07/lambda_rpc/config.py`) |

Example of a refused setting:

```
$ STUDIO_ARGON2_MEMORY_KIB=8192 .venv/bin/python server.py
configuration error: STUDIO_ARGON2_MEMORY_KIB must be at least 19456
```

Limits that are not configurable (body sizes, field lengths, page sizes,
per-account capacity) are in `studio_db/config.py` and
[`API.md` §17](API.md).

## Database

- **Location:** `data/studio.sqlite3` under `MySolution/` unless
  `STUDIO_DB_PATH` is set. SQLite also keeps `studio.sqlite3-wal` and
  `studio.sqlite3-shm` next to it while the server runs.
- **Permissions:** the server creates the directory with mode `0700` and the
  file with mode `0600`, because the file holds password verifiers. `check`
  warns if the file is readable by others.
- **Durability settings** on every connection: `foreign_keys=ON`,
  `journal_mode=WAL`, `synchronous=FULL`, `busy_timeout=5000`. Every mutation
  runs in one `BEGIN IMMEDIATE` transaction, and the success response is sent
  only after `COMMIT` returns. A crash leaves either the old state or the
  complete new state.
- **What is stored:** accounts (user ID, display username, lowercase key,
  Argon2id verifier, creation time), programs, collections, ordered cases,
  revisions, timestamps and owner IDs. Tables: `accounts`, `programs`,
  `collections`, `cases`.
- **What is not stored:** sessions, CSRF contexts and tokens, throttle
  counters and list cursors. They live in server memory ([`API.md` §20](API.md)).
- **Schema migrations:** the version is kept in `PRAGMA user_version`
  (currently 1). At startup and in `admin init`, `studio_db/schema.py`
  applies each missing migration step in its own transaction. A database
  with a newer version than the code knows is refused.

## Backup, restore and recovery

All database administration is one command, run from `MySolution/`:

```bash
.venv/bin/python -m studio_db.admin init    [--db PATH]
.venv/bin/python -m studio_db.admin check   [--db PATH]
.venv/bin/python -m studio_db.admin backup  [--db PATH] [--out FILE | --dir DIR]
.venv/bin/python -m studio_db.admin restore BACKUP [--db PATH] [--yes]
```

`--db` defaults to `STUDIO_DB_PATH`, or `data/studio.sqlite3`. Exit codes:
`0` OK, `1` a check failed, `2` usage or environment error. The output shows
only file names, the schema version and row counts, never row contents,
usernames or verifiers. `--help` works on every subcommand.

### Integrity check

```bash
.venv/bin/python -m studio_db.admin check
```

```
database: .../MySolution/data/studio.sqlite3
schema version: 1 (expected 1)
journal mode: wal
counts: accounts=1, programs=1, collections=0, cases=0
result: OK
```

`check` opens the file read-only and never creates it. It runs
`PRAGMA integrity_check` and `PRAGMA foreign_key_check`, checks that the
schema version equals the current one, and checks that the only tables are
`accounts`, `programs`, `collections` and `cases`. It is safe while the
server runs.

### Backup

```bash
.venv/bin/python -m studio_db.admin backup                 # backups/studio-<UTC time>.sqlite3
.venv/bin/python -m studio_db.admin backup --dir /some/dir # /some/dir/studio-<UTC time>.sqlite3
.venv/bin/python -m studio_db.admin backup --out FILE      # exactly FILE (must not exist)
```

- Backups go to `backups/` under `MySolution/` by default. The directory is
  created with mode `0700` and each backup file has mode `0600`.
- The backup uses SQLite's online backup API, so it is **safe while the
  server is running** and sees one consistent committed state.
- It is written to a temp file, validated like `check`, and only then
  renamed into place. It refuses to overwrite an existing file or to write
  onto the live database or its `-wal`/`-shm` files.
- The backup is a self-contained single file (rollback-journal mode), so it
  can be copied on its own.

### Handling backups

A backup contains every account, every password verifier and every library
record. Verifiers are not passwords, but they allow offline guessing, so
**treat backups as sensitive**: keep them readable only by the operator
(the tool already uses `0600` files in a `0700` directory), do not commit
them, and do not put them on shared or public storage. A backup contains no
sessions, no session IDs, no CSRF tokens and no secrets such as keys or
environment files: none of these are ever in the database, and `backup`
refuses to finish if the copy has any table other than the four expected
ones.

### Restore

```bash
# 1. stop the server (Ctrl+C)
# 2. restore
.venv/bin/python -m studio_db.admin restore backups/studio-20261214T042718Z.sqlite3
# 3. start the server again
.venv/bin/python server.py
```

What `restore` does, in order:

1. **Validates the backup first** (integrity, foreign keys, schema version,
   tables). If it fails, it stops with exit code 1 and the live database is
   not touched.
2. **Refuses if the server is running.** It takes an exclusive lock on the
   live database; if any other process has it open, it stops with
   `error: the live database is in use (is the server running?): stop the server first`.
   A running server would keep using the old file through its open
   connections, so it must be stopped first.
3. Asks you to type `yes` (skip with `--yes`).
4. Makes a **safety copy** of the current live database next to it:
   `data/studio.sqlite3.pre-restore-<UTC time>` (mode `0600`).
5. Copies the backup to a temp file next to the live database, validates the
   copy, then swaps it into place and removes stale `-wal`/`-shm` files.
6. Runs `check` on the restored database and prints the result.

**Restore never revives sessions.** Sessions are only in server memory, the
server had to be stopped for the restore, and the database never holds
sessions. After the restart everyone signs in again with the password stored
in the restored database. If a password was changed after the backup was
taken, the older password from the backup applies again.

The restored file reports `journal mode: delete` in the restore output; the
server switches it back to WAL when it opens it.

**Migrating an older backup.** `restore` only accepts a backup whose schema
version equals the current one. For a backup made by an older version of
the code, migrate a copy first, then restore the copy:

```bash
cp backups/old.sqlite3 /tmp/old-copy.sqlite3
.venv/bin/python -m studio_db.admin init --db /tmp/old-copy.sqlite3
.venv/bin/python -m studio_db.admin restore /tmp/old-copy.sqlite3
```

A backup from a newer version is refused.

### Recovery runbook

**(a) The server crashed or the machine lost power.**

1. Start the server again: `.venv/bin/python server.py`. SQLite recovers
   from its write-ahead log on open, so every committed mutation is there and
   no partial one is.
2. Run `.venv/bin/python -m studio_db.admin check`. It should print
   `result: OK`.
3. Users sign in again (sessions were in memory). Unsaved edits in an open
   studio tab are kept, and the save is retried after sign-in.

Do not delete the `-wal` file after a crash: it may hold committed
transactions that have not been copied into the main file yet.

**(b) The database is damaged** (`check` prints `result: FAILED`, or the
server logs storage errors).

1. Stop the server.
2. Run `.venv/bin/python -m studio_db.admin check` and keep the output.
3. Restore the latest good backup:
   `.venv/bin/python -m studio_db.admin restore backups/<latest>.sqlite3`.
   The damaged file is kept as `data/studio.sqlite3.pre-restore-<UTC time>`.
4. Start the server and run `check` again.
5. Changes made after that backup are lost. Tell users to sign in again and
   to check their latest work.

Backups are only as recent as the last `backup` run. In local use there is
no scheduled backup; run it before risky changes, and keep copies somewhere
other than the live disk. The public deployment backs up at every start and
every 6 hours while it runs ([Backups](#backups)).

## Data retention and account deletion

There is no account-deletion endpoint. Accounts and their programs,
collections and cases are kept until an operator removes them from the
database. The schema is ready for that: deleting an `accounts` row cascades
to the account's programs and collections, and deleting a collection
cascades to its cases (foreign keys with `ON DELETE CASCADE`, enabled on
every connection). Sessions are not in the database; an operator who deletes
an account while the server runs should restart it so the account's sessions
end. Deleting a program never affects test cases, because each case holds its
own copy of the source.

## Running tests

From `MySolution/`:

```bash
.venv/bin/python -m pytest          # the whole suite
.venv/bin/python -m pytest -rs      # also show why tests were skipped
```

The suite uses the Flask test client against a real app: every test app gets
its own temporary SQLite database, the real authentication layer and real
Argon2id hashing. Test-only helpers (fake clocks, small limits, injected
crash points) are marked `TEST-ONLY HELPER` where they are used and are
listed in [TESTING.md](TESTING.md#test-only-helpers). The files are grouped by
number:

| Files | What they cover |
| --- | --- |
| `test_01` – `test_08` | The Assign09 API suite, converted to signed-in, per-account requests on SQLite |
| `test_10` – `test_14` | Registration, passwords and blocklist, sign-in, sessions and cookies, CSRF and Origin, throttling |
| `test_20` – `test_24` | Ownership and isolation between accounts, persistence across restarts, interrupted transactions, the admin CLI |
| `test_09`, `test_30` | Integration with the real LAMBDA3 service and the browser end-to-end run |

### Browser end-to-end test

```bash
node tests/e2e_browser.mjs
```

The script starts `server.py` itself on port 8790 (set `E2E_PORT` to change
it) with a throwaway database, drives the real studio in headless Chromium,
and uses real Argon2id and the real LAMBDA3 behind `/rpc`. Nothing is
mocked. It registers and signs in, checks the cookie attributes and that the
page holds no credentials, saves and reloads a program, runs it, restarts
the server mid-edit to force a `401` and checks that the edit survives the
sign-in dialog and is saved afterwards, runs a collection with an
expected-value case and an expected-syntax-error case, signs out, and scans
the server log for secrets. Exit code 0 means every step passed; 77 means
`playwright-core` or Chromium is missing.

`tests/test_30_e2e_browser.py` runs the same script from pytest and skips it
(with the reason shown by `pytest -rs`) when Node, `playwright-core` or
Chromium is not available.

### Assign07 tests

The copied JSON-RPC service keeps its own suite:

```bash
cd Assig07 && ../.venv/bin/python -m pytest
```

Results from the final run, and the mapping from each requirement to test
names, are in [`TESTING.md`](TESTING.md).

## Endpoints

All `/api/v1` responses carry `Cache-Control: no-store, no-transform`. "Origin + CSRF"
means an allowed `Origin` header and a valid `X-CSRF-Token`.

| Method and route | Access |
| --- | --- |
| `GET /api/v1/health` | Public |
| `GET /api/v1/auth/csrf` | Public bootstrap |
| `POST /api/v1/auth/register` | Pre-auth; Origin + CSRF |
| `POST /api/v1/auth/login` | Pre-auth; Origin + CSRF |
| `POST /api/v1/auth/logout` | Session; Origin + CSRF |
| `GET /api/v1/auth/me` | Session |
| `PUT /api/v1/auth/password` | Session; Origin + CSRF |
| `POST`, `GET /api/v1/programs` | Session (`POST`: Origin + CSRF) |
| `GET`, `PUT`, `DELETE /api/v1/programs/{id}` | Session (`PUT`, `DELETE`: Origin + CSRF) |
| `POST`, `GET /api/v1/collections` | Session (`POST`: Origin + CSRF) |
| `GET`, `PUT`, `DELETE /api/v1/collections/{id}` | Session (`PUT`, `DELETE`: Origin + CSRF) |
| `POST /api/v1/collections/{id}/cases` | Session; Origin + CSRF |
| `PUT`, `DELETE /api/v1/collections/{id}/cases/{case_id}` | Session; Origin + CSRF |
| `POST /rpc` | Public; `Origin` checked only if present |

A missing, expired or revoked session gets JSON `401` (never a redirect).
Another account's record gets the same `404` as an unknown ID. Request and
response schemas, status codes and curl-style examples for every route are in
[`API.md` §15 and §23](API.md) and [`openapi.yaml`](openapi.yaml); `/rpc` is
specified in [`Assig07/RPC.md`](Assig07/RPC.md).

## Limitations

- **No email verification, no password reset, no account recovery, no
  multi-factor authentication, no identity proofing.** A username and a
  password are the only credential. A forgotten password cannot be
  recovered; an operator would have to work on the database directly. This
  classroom account system does not prove who anyone is.
- **No production operations:** no monitoring or alerting, no log rotation
  or retention policy. The app itself speaks plain HTTP on loopback; HTTPS
  comes from Cloudflare in front of it.
- **Availability depends on one sandbox.** The public site runs in one
  Daytona sandbox. `deploy/keep-running.sh` restarts the deployment after a
  crash, but nothing starts it again if Daytona restarts the sandbox itself,
  and there is no second replica.
- **Sessions end on every restart.** Sessions, CSRF contexts, throttle
  counters and list cursors are in one process's memory. Every restart of
  the app signs everyone out (saved data is not affected), and a second
  process could not share them.
- **Backups are in the same sandbox** as the database unless someone copies
  them elsewhere, and none are taken while the deployment is stopped.
- **Throttling** is per client address. Behind a proxy or tunnel, if
  `STUDIO_CLIENT_IP_HEADER` is not configured, every client has the proxy's
  address and all clients share one client key; the public deployment sets
  it to `CF-Connecting-IP`. Guessing one account's password from many
  addresses is limited only per address; the 15-character minimum and the
  blocklist are the defense there. Library routes and `/rpc` are not rate
  limited.
- **`/rpc` is public.** Anyone who reaches the site can have the server evaluate
  LAMBDA programs without an account, within the limits in
  [`Assig07/RPC.md`](Assig07/RPC.md).
- **Open registration.** Anyone with the URL can create accounts; see
  [Who can register](#who-can-register).
- No account deletion endpoint and no version history of records.

## Do not submit

These are local only and are in `.gitignore`:

- `.venv/` (virtual environment)
- `tests/node_modules/` (Node dependency for the browser test)
- `data/` (the live database, which holds password verifiers)
- `backups/` and any `*.pre-restore-*` safety copies
- caches such as `__pycache__/`

These are outside the repository and must never be copied into it:

- the contents of `~/.cloudflared/`: `cert.pem`, the tunnel credentials
  `<UUID>.json` and the real tunnel config `lambda-studio.yml`
- the deployment data directory `~/lambda-studio/`: the public database,
  its backups and safety copies, the logs, and the `check-state.json` file
  of `public_check.py`, which holds a test account's password
