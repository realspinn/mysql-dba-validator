# Public website and hosted online demo

Two services, kept apart:

| What | Where | Address |
|---|---|---|
| The product homepage, static files only | Cloudflare Pages (Free) | `https://mysql-dba-validator.pages.dev` |
| The online demo: validator and API (and its own copy of the homepage) | Render (Free) | `https://mysql-dba-validator-demo.onrender.com` |
| Desktop downloads | GitHub Releases | `releases/latest` |

## Public website (Cloudflare Pages)

`python site/build.py` writes the website to `site/dist/`: the homepage already built
from `web/` (`frontend/app/home.html`), the files it asks for, and the files in `site/`
(headers, redirects, 404 page, `robots.txt`, `sitemap.xml`, social image). It needs
Python 3 only; no packages and no Node, because CI already checks that the built
homepage matches its source. `/demo` redirects to the demo on Render. The workspace and
the API are not published here, and there are no Pages Functions, so every request is a
static asset request, which Cloudflare does not charge for. The Free plan allows 500
builds a month.

Pages was chosen over Workers Static Assets for the `pages.dev` address. Cloudflare
recommends Workers for new projects (checked December 2026), so revisit this if Pages
loses something the site needs.

### Set up once, in the Cloudflare dashboard

Use **Connect to Git**, not Direct Upload: a Direct Upload project cannot be connected
to Git later.

1. Workers & Pages, create, Pages, connect to Git. Give the Cloudflare GitHub App access
   to this repository only.
2. Project name `mysql-dba-validator`, production branch `main`.
3. Framework preset: none. Build command `python site/build.py`. Build output directory
   `site/dist`. Root directory: leave empty.
4. Environment variable `SKIP_DEPENDENCY_INSTALL` = `1` (production and preview), so the
   application's `requirements.txt` is not installed.
5. Deploy. If Cloudflare gives the project another address because the name is taken,
   change the address in `web/home.html`, `site/robots.txt`, `site/sitemap.xml`,
   `site/_headers`, `tests/test_public_site.py` and `tests/test_homepage.py`, and rebuild `web/`.

Then check over HTTPS: `/` loads with its images, `/demo` lands on the Render demo,
`/nope` shows the 404 page, `/robots.txt` and `/sitemap.xml` answer.

### Deployments and rollback

A push to `main` deploys production. Other branches and pull requests from this
repository get preview addresses, which are sent with `X-Robots-Tag: noindex`. To roll
back, open the project's **Deployments**, choose an earlier successful production
deployment and roll back to it; then revert the commit on `main`, or the next push
deploys it again. To stop using the site altogether, share the Render address again:
the demo service and its homepage are unaffected by anything done here.

A custom domain is optional and not set up. Adding one later means adding it to the
Pages project and changing the address in the files listed above.

## Hosted online demo

`MDV_PUBLIC_DEMO=1` runs the server as the public online demo: the homepage at `/` and
the validator at `/demo`, for static analysis of SQL text only. The downloaded
application never sets it and is unchanged.

## What the server enforces

With `MDV_PUBLIC_DEMO=1` (read once at startup; requests cannot change it):

- Only these routes are served: `GET /`, `GET /demo`, `GET /api/health`,
  `POST /api/validate` and `GET /static/assets/*`. Everything else, including the
  connection test, database discovery, evidence, heartbeat and update-check routes and
  the API docs (`/docs`, `/redoc`, `/openapi.json`), returns 404 before route code runs.
- `POST /api/validate` accepts the SQL text alone. Any connection field (`host`,
  `port`, `username`, `password`, `database`, `mode`), even empty or null, is refused
  with 403 before the target is classified, so no host name is looked up and no socket
  or MySQL connection is opened. Unknown or nested fields are refused with 422; values
  are not echoed.
- At most two validations run at once in the server process (the start command runs
  one process); another request gets 503 with `Retry-After`.
- Request bodies are limited to 400 KiB (64 KiB of SQL at JSON's worst-case escaping,
  plus room). A larger declared `Content-Length` is refused at once; a chunked body or
  one that exceeds its declared length is cut off once the limit is reached.
- Only the host names in `MDV_ALLOWED_HOSTS` are answered (not `127.0.0.1` or
  `localhost` unless listed). Forwarded headers are not used.
- `/api/health` returns `{"status": "ok"}` and never contacts MySQL, even if `MYSQL_*`
  variables are set.
- The Content-Security-Policy allows the page to call only its own server (no local
  connector address). The page shows the SQL privacy notice and hides the connection,
  connector and database controls.

The server refuses to start if `MDV_PUBLIC_DEMO` is anything other than unset, `0` or
`1`, if `MDV_ALLOWED_HOSTS` has no valid host name, or if `CORS_ALLOW_ORIGINS` is set.
On Render (which sets `RENDER=true` in every service) it also refuses to start unless
`MDV_PUBLIC_DEMO=1`, so a missing setting cannot publish the full local application.

`MDV_HOMEPAGE_PREVIEW=1` is different: a local routing preview with none of the above.

## Download links and releases

The homepage's download menu opens GitHub's
`https://github.com/realspinn/mysql-dba-validator/releases/latest`, which GitHub
redirects to the release marked **Latest** (never a draft or, unless marked Latest by
hand, a prerelease). Publishing a desktop release therefore updates where visitors go
without redeploying the demo. The menu opens the release page rather than a file
because the asset names include the version.

Publishing a release does not redeploy the demo itself; it keeps running the commit
last deployed. A change to the demo's code still needs CI and a manual deploy of the
verified commit. The desktop app's update check reads GitHub's release API on the
user's machine; the Windows app then downloads the release file itself, and on macOS the
browser does. Neither uses these links.

## SQL privacy

Submitted SQL is sent to the hosted server and analysed in memory. The application does
not store it, log it or send it anywhere else. The server's access log records the
method, path and status of each request, not bodies. The hosting provider's own
request logging and retention are outside the application's control and are not
covered by this statement.

## Render (Free)

`render.yaml` describes one Python web service on the Free plan with auto-deploy off.
Creating it requires connecting the repository in the Render Dashboard; nothing in this
repository does that. If it is used as a Blueprint, also turn off **Auto Sync** in the
Blueprint's settings: auto-sync is on by default and applies `render.yaml` changes on
every push, independently of `autoDeployTrigger`.

| Setting | Value |
|---|---|
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn backend.main:app --host 0.0.0.0 --port $PORT --workers 1` |
| Health check path | `/api/health` |
| `MDV_PUBLIC_DEMO` | `1` |
| `MDV_ALLOWED_HOSTS` | the service's host name, such as `<name>.onrender.com`, plus any custom domain (comma-separated) |
| `PYTHON_VERSION` | `3.14.8` |
| `MDV_TRUSTED_PROXY_HOPS` | leave **unset** until the number of proxies that append to `X-Forwarded-For` on this service has been measured. Unset: no per-client limit, only the global limit applies |
| `MDV_LIMIT_GLOBAL_RATE`, `MDV_LIMIT_GLOBAL_BURST`, `MDV_LIMIT_CLIENT_RATE`, `MDV_LIMIT_CLIENT_BURST` | optional; defaults 1.0, 24, 0.25, 16 (units of 4 KiB of SQL). Bursts below 16 stop the server from starting |

Set no database, connector or cloud credentials. The demo does not use them.

Render's documentation (checked November 2026) states for Free web services: 750
instance hours per workspace per month; spin-down after 15 minutes without inbound
traffic and about a minute to start again; a single instance; no persistent disk
(files are lost on restart or redeploy); outbound bandwidth and build minutes come from
the workspace allowance, and a Free service is suspended for the rest of the month if
bandwidth is exceeded without a payment method. Render terminates TLS and redirects HTTP
to HTTPS. Its health checks send the service's `onrender.com` name, or a verified custom
domain once there is one, as `Host`: add a custom domain to `MDV_ALLOWED_HOSTS` before
verifying it, or the health checks get 400 and Render restarts the service. The Free
instance's CPU and memory were not stated on the pages checked.

## Rollback and emergency stop

- **Stop public access at once:** suspend the service in the Render Dashboard (service
  settings). Deleting a service that a Blueprint manages is not enough: the next
  Blueprint sync recreates it. Remove it from `render.yaml` and sync first, then delete it.
- **Go back to a known-good commit:** Deploys, then Manual Deploy, then "Deploy a
  specific commit"; or roll back to a previous successful deploy whose build is still
  retained (Render keeps a plan-dependent number of builds). Choose only a commit that
  includes the public demo mode (this change or later). An earlier commit runs the full
  local application, with its connection routes, on the public address.
- **Fix a configuration mistake:** correct the environment variable and redeploy. A
  wrong `MDV_PUBLIC_DEMO` value or a missing `MDV_ALLOWED_HOSTS` stops the server from
  starting, so the previous deploy keeps serving.

If a security problem is found in the live demo, suspend the service first.

## Not covered

- A few expensive requests can still keep the demo busy: the worst 64 KiB inputs cost
  about 3 to 5 CPU seconds on the assessment PC (a slow 4 GB machine), and longer on a
  small instance (Render's CPU is unmeasured). The concurrency limit stops them piling
  up and other visitors get a "busy" answer rather than a queue; in local tests under
  saturating load that answer took several seconds, so it is not instant, and it does
  not prevent the slowdown. Rate limits (global, and per client only when `MDV_TRUSTED_PROXY_HOPS` is set,
  see `docs/security/RATE_LIMITING_DESIGN.md`) limit how much work is admitted; they are
  in process memory, reset on restart and were not measured on Render. Behind Render's
  proxy every request arrives from the proxy's address, so by default there is no
  per-client limit.
- The checks above are tested with the FastAPI test client, direct ASGI calls and a
  local Uvicorn process. They have not been verified on Render itself.
