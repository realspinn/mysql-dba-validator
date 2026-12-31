# Static-only mode

This project has no hosted website or web app. People use the Windows desktop
application or run it from source (see the [README](../README.md#run-from-source)).

The code still has a restricted mode, `MDV_PUBLIC_DEMO=1`, which serves a homepage at
`/` and the validator at `/demo` for static analysis of SQL text only. It is not
deployed anywhere. The downloaded application never sets it.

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

## SQL privacy

In this mode, submitted SQL is sent to the server and analysed in memory. The application does
not store it, log it or send it anywhere else. The server's access log records the
method, path and status of each request, not bodies. A hosting provider's or proxy's
own logging is outside the application's control.

## Not covered

A few expensive requests can keep a server in this mode busy. The concurrency and rate
limits bound how much work is admitted (see
[security/RATE_LIMITING_DESIGN.md](security/RATE_LIMITING_DESIGN.md)); they are kept in
process memory and were measured locally only.
