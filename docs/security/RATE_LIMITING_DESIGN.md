# Public demo rate limiting and resource control: design

Branch `security/demo-rate-limiting`. Scope: `POST /api/validate` in the public demo
(`MDV_PUBLIC_DEMO=1`). The desktop application is unchanged. This is an engineering
design and test record, not a penetration test or certification.

Labels used below: **MEASURED** (run on the assessment PC, a slow 4 GB Windows machine,
not on Render), **SOURCE** (stated by the cited document), **INFERRED**, **UNKNOWN**.

## 1. Sources read

Read in full or in the relevant part (the fetch tool could not read all of them):

| Source | What it was used for |
| --- | --- |
| OWASP API4:2023 Unrestricted Resource Consumption | SOURCE: limit sizes of inputs, rate-limit per client, stricter policy for expensive endpoints; batching can defeat plain request-rate limits |
| OWASP Denial of Service Cheat Sheet | SOURCE: avoid CPU heavy operations, cheap validation first, limit request size, define a load limit |
| AWS API Gateway throttling | SOURCE: token bucket; burst is bucket size; throttles are "best effort", "targets rather than guaranteed request ceilings" |
| AWS resilience mitigation strategies | SOURCE: rate limiting, load shedding, bounded queue depth, backoff with jitter |
| Google SRE, Handling Overload and Service Best Practices | SOURCE: queries differ in cost, so QPS is a poor capacity measure; reject what cannot be served rather than queue; rejecting still costs CPU; clients retry with backoff and jitter |
| Stripe, Scaling your API with rate limiters | SOURCE: request-rate limiter first, concurrent-request limiter for CPU-heavy endpoints, load shedding as last defence, token bucket, dark launch |
| Render DDoS article and web services docs | SOURCE: all traffic passes Cloudflare; Layer 7 abuse such as API abuse is "not fully covered by edge protection"; the app sees the proxy address and must read `x-forwarded-for`; free services run a single instance |
| Cloudflare rate limiting rules | SOURCE: counters are approximate and lag; not a precise cap. Not used directly (no Cloudflare configuration here) |
| MDN X-Forwarded-For | SOURCE: use only entries added by trusted proxies, counted from the right; combine duplicate header lines; if the origin is reachable directly no part of the list is trustworthy |
| FastAPI behind a proxy, Uvicorn proxy headers | SOURCE (FastAPI): trusting all addresses with `--forwarded-allow-ips="*"` is only safe if only the proxy can reach the server. The installed Uvicorn 0.52.4 source was read instead of its settings page (the page could not be fetched): default trusted address is `127.0.0.1`, the rightmost untrusted entry is used |
| IETF `draft-ietf-httpapi-ratelimit-headers` | SOURCE: still an Internet-Draft (version -12 when checked), not an RFC. Not used. RFC 6585 (429) and RFC 9110 (Retry-After) are used |
| Three Medium articles | NOT READ: the site returned HTTP 403 to the fetch tool. No claim here depends on them; algorithm comparisons below come from the primary sources and from reasoning |
| OWASP Web Security Testing Guide, rate limiting page | NOT READ: the URL redirected to the site root |

## 2. Current architecture (before this change)

- FastAPI app (`backend/main.py`), one Uvicorn process (`--workers 1`, `render.yaml`), free
  Render plan, so one instance. No Redis or other shared store.
- The demo serves only `GET /`, `GET /demo`, `GET /api/health`, `POST /api/validate` and
  two static asset prefixes. Everything else is 404 before route code runs
  (`PublicDemoGuard`). WebSocket connections are closed.
- Body bounded before buffering (`PUBLIC_MAX_BODY_BYTES`). SQL limited to 64 KiB
  (`MAX_SQL_BYTES`) and 16 statements.
- `POST /api/validate` is a synchronous route, so it runs in the AnyIO thread pool.
  Analysis is pure Python (sqlglot), CPU bound, and holds the GIL.
- Existing control: a non-blocking `BoundedSemaphore(2)` returning 503 `server_busy`.
- No per-client limit, no forwarded-header handling (Uvicorn ignores them from any address
  but `127.0.0.1`).

Endpoint cost map in the demo: `GET /api/health` trivial, never probes anything; `GET /`,
`/demo`, static files cheap; `POST /api/validate` the only expensive route (up to about
5 CPU seconds locally). Connection, diagnostics, evidence, update and heartbeat routes
are not reachable in the demo and are not limited here.

## 3. MEASURED cost of one validation

In-process CPU seconds of `_validate`, single thread, sqlglot 30.21.0:

| Shape | 1 KiB | 4 KiB | 16 KiB | 64 KiB |
| --- | --- | --- | --- | --- |
| join chain | 0.11 | 0.36 | 1.16 | 4.6 (earlier assessment) |
| IN list | 0.13 | 0.48 | 1.25 | 5.1 |
| OR chain | 0.14 | 0.45 | 1.47 (`sql_too_complex`) | 3.8 (earlier assessment) |
| UNION chain | 0.08 | 0.31 | 1.14 | 3.0 (earlier assessment) |
| deep nesting | 0.03 | 0.28 | 1.09 | 4.9 |
| simple SELECT | about 0.00 | | | |

Cost grows roughly linearly with size, about 0.07 CPU seconds per KiB in the worst case.
That is why cost is charged by size (section 5). Render's CPU share is UNKNOWN; absolute
times there may be several times longer.

## 4. Attack scenarios considered

1. One client sends many small requests: per-client bucket (429).
2. One client sends a few 64 KiB worst-case requests: size-weighted cost; concurrency cap.
3. Many clients (or one with many addresses) send expensive requests: global bucket and
   concurrency cap (503). Per-client limits alone cannot stop this (OWASP, Stripe).
4. Forged `X-Forwarded-For` to get fresh allowances, or to put an innocent address in
   someone else's bucket: only the entry a configured number of trusted proxies added is
   read (section 6); by default none is.
5. Oversized or malformed bodies repeated: refused by the existing guard (413) before any
   analysis; SQL over 64 KiB inside the body limit is charged the maximum cost.
6. Growing limiter memory with many addresses: the client table is bounded (section 7).
7. Retry storms: 429 and 503 carry `Retry-After`; the page never retries automatically.
8. Slow single request that monopolises the demo: bounded by the 64 KiB input limit and
   the cost bucket, not by a timer (section 8).

## 5. Algorithm

Compared: token bucket, sliding-window counter, sliding-window log, fixed-window counter.

- Fixed window allows up to twice the rate across a boundary. Rejected.
- Sliding-window log stores a timestamp per request: memory grows with traffic. Rejected.
- Sliding-window counter approximates and is awkward with weighted costs. Rejected.
- **Token bucket selected.** It allows a controlled burst, a sustained rate, has O(1) state
  per client, refills predictably, and takes a weighted cost naturally (AWS, Stripe).

Cost per request: `ceil(sql_bytes / 4096)`, from 1 to 16 units, taken from the UTF-8 length
of the SQL after the request is parsed. Basis: the linear MEASURED cost above, so a 64 KiB
request is charged sixteen small ones. Every burst must be at least 16 or the largest
request could never be admitted; the server refuses to start with a smaller burst.

Two buckets are checked and charged together under one lock, so a request is admitted by
both or by neither (no refund step, no ordering race). Defaults:

| Bucket | Burst (units) | Refill (units/s) | Meaning |
| --- | --- | --- | --- |
| per client | 16 | 0.25 | 16 small requests, then one per 4 s; or one 64 KiB request, then a 64 s wait |
| global | 24 | 1.0 | about 0.3 CPU seconds per second in the worst measured case; at most one 64 KiB request per 16 s sustained |

These are conservative starting values chosen from the local measurements. They are **not
measured on Render** and are set by environment variables (`MDV_LIMIT_GLOBAL_RATE`,
`MDV_LIMIT_GLOBAL_BURST`, `MDV_LIMIT_CLIENT_RATE`, `MDV_LIMIT_CLIENT_BURST`). A value below
the minimum, not a number, or NaN stops the server from starting. No request can change
them.

Order for `POST /api/validate`: route allowlist and body bound (existing) -> parse body ->
admission check (this change) -> concurrency cap of 2 (existing, non-blocking) -> analysis.
The admission check runs before the semaphore is taken, so nothing in it can leave a slot
held. Slot release is the first statement of the `finally`.

Responses:

- **429** `{"error":"rate_limited","retry_after_seconds":n}` with `Retry-After`: this
  client has used its own allowance.
- **503** `{"error":"server_busy"}` with `Retry-After`: the global allowance or the
  concurrency cap is spent, or the limiter itself failed.
- `Retry-After` is whole seconds, at least 1, from the bucket's refill time. The IETF
  `RateLimit` headers are not sent because they are still a draft.
- A request refused by the concurrency cap has already spent tokens (no refund). Retrying
  while busy therefore costs allowance, which discourages hammering.

## 6. Client identity

- UNKNOWN: how many proxies append to `X-Forwarded-For` on Render, and whether a client's
  own value is kept or overwritten. Render's documents do not say, and nothing was deployed
  or measured there.
- SOURCE (Uvicorn source): by default only `127.0.0.1` is trusted, so on Render the
  connection address is the shared proxy address.
- Therefore the default is **no per-client limit**: with `MDV_TRUSTED_PROXY_HOPS` unset,
  no header is believed and only the global bucket and concurrency cap apply. This is
  deliberate and documented, not hidden. A per-client bucket keyed on the proxy address
  would let one visitor lock out everyone.
- With `MDV_TRUSTED_PROXY_HOPS=N` (N from 1): all `X-Forwarded-For` header lines are joined
  in order, the entry N places from the right is used, and it must be a plain IP address.
  The leftmost entries, which a client can write, are never used. A list shorter than N, an
  address with a port, `unknown`, bytes that are not ASCII, or any other text gives no
  identity for that request (global limit only).
- IPv4-mapped IPv6 addresses count as the IPv4 address. IPv6 addresses are keyed by their
  /64 prefix. Equivalent spellings give one key.
- **Do not set `MDV_TRUSTED_PROXY_HOPS` until the hop count has been measured on the
  deployment.** Setting it too high gives clients that are in fact client-controlled
  entries; too low gives a proxy address shared by all.
- `--forwarded-allow-ips="*"` is not used. `CF-Ray` is not used for identity.
- Not done: authenticated identities (the demo is anonymous), IP bans, CAPTCHAs.

## 7. State, storage and failure behaviour

- In process memory only. Not shared between processes or instances, lost on restart. With
  several workers or instances the allowance multiplies by their number; Render's free plan
  is one instance. A shared store (for example Render Key Value) was **not** added: no
  deployment needs it, and it would add an outage mode and cost.
- Client table: at most 4096 entries, least recently used first. An entry idle for
  burst/rate seconds equals a fresh bucket and is dropped when a new client arrives; when
  full the oldest entry is evicted. Keys are only normalised IP addresses, never paths,
  queries or raw header text. MEASURED: server memory stayed at 55 to 58 MB across 24,000
  distinct client addresses. Eviction under a flood of addresses gives evicted clients a
  fresh bucket; the global bucket still applies.
- Limiter failure on the expensive route fails **closed**: any exception in the limiter
  gives 503 `server_busy` and holds no slot. Health, pages and assets do not touch the
  limiter and keep working. There is no fallback layer or circuit breaker.
- Counters (admitted, rate limited, busy, limiter errors, completed, active, longest
  analysis seconds) are kept in memory and logged as one WARNING line per kind per 30
  seconds on a rejection. They contain no addresses, paths or SQL. They are not served on
  `/api/health`, which the demo contract keeps free of deployment information. Whether
  Render's own request metrics show the 429 and 503 counts is UNKNOWN (not checked).
- Shadow mode was not built. The demo enforces its limits by default and the limits cannot
  be switched off by a request.

## 8. Timeouts: what was rejected

A hard timeout on the synchronous analysis was considered and **rejected**. Python cannot
stop a running thread. Injecting an exception into the thread (`PyThreadState_SetAsyncExc`)
can land inside the code that releases the concurrency slot, leave sqlglot's shared caches
half-built, or be swallowed by the many `except Exception` blocks on the analysis path. A
timer that only cancels an asynchronous wait would not stop the CPU work. The work is
bounded instead by the 64 KiB input limit, the 16 statement limit, the size-weighted global
bucket and the concurrency cap. If a hard wall-clock limit is wanted later, the safe tool is
a subprocess that can be killed; that costs memory on a free instance and is a separate
decision.

## 9. Testing

- `tests/test_rate_limit.py` (unit, controlled clock): cost bounds, construction checks,
  initial capacity, spend, refill, burst cap, retry time, empty bucket, a clock that does
  not advance or goes back, independent clients, global bucket, atomic two-bucket check,
  table bound, LRU eviction, idle expiry, exact admitted totals under 64 concurrent threads,
  identity parsing (forged leftmost entries, duplicate headers, short lists, invalid and
  non-ASCII values, ports, IPv6 /64, mapped addresses, spelling variants), log throttling.
- `tests/test_rate_limit_api.py` (FastAPI TestClient): below, at and above the allowance,
  429 and 503 bodies and `Retry-After`, independent clients, forged and duplicate headers,
  default global-only mode, size cost, oversized and malformed repeats, unlimited health,
  pages and desktop mode, failing limiter and failing analysis releasing the slot, no SQL
  or addresses in logs, bad configuration refusing to start, requests unable to change limits.
- `web/tests/rateLimitMessage.test.mjs`: the page's wording for 429 and 503.
- Load test against a disposable local Uvicorn on `127.0.0.1` (never the hosted demo), run
  from a script kept outside the repository, reported in section 10. Local numbers only.
- Not tested: a real Render proxy, several workers or instances, a real browser, Redis.

## 10. MEASURED local load results

Assessment PC, local Uvicorn, one worker, load generator on the same machine (so it competes
for CPU). These are not Render figures.

| Scenario | Result |
| --- | --- |
| 100 small requests, one client | 16 x 200, 84 x 429, `Retry-After: 4`; rejection median 4.9 ms |
| 100 malformed SQL requests, one client | 16 analysed, 84 x 429, rejection median 5 ms |
| 100 oversized bodies | 100 x 413; the same client's next small request is 200 (not charged) |
| 640 small requests, 64 threads, 640 claimed addresses, default mode | 26 x 200, 614 x 503; bound was 54; server CPU peak 104%, memory 67 MB |
| 16 clients, one 10.6 KB expensive request each | 2 x 200 (concurrency cap), 14 x 503; refusals took a median 2.8 to 3.9 s |
| 8 clients, one 64 KB expensive request each | 1 x 200 (9.7 s), 7 x 503; peak memory 89 MB |
| 24,000 distinct client addresses | memory 57.6, 54.9, 55.3 MB at 1, 12,000 and 24,000: bounded |
| after traffic stops | server CPU 0% |
| restart | quota state reset (200 on the first request) |
| limiter code | 23 microseconds per request |

Findings stated plainly:

- Under saturating expensive load, refusals are **not** instant: 2.7 to 3.9 s here. A 0.5 ms
  GIL switch interval did not change this (2.7 s), so the cause is not isolated (CPU
  starvation of the request threads by the analysis threads and a loaded 4 GB machine are
  likely contributors). The route is synchronous, so the admission check itself runs in
  the AnyIO thread pool (40 threads by default): with more requests than that in flight,
  the rest wait before they can be refused. The load test used at most 16 expensive
  clients and did not exercise this, so how long refusals take under a larger flood is
  UNKNOWN. Moving the check into async code is a possible later improvement.
- The first request after start took 2.3 s (lazy imports).
- The demo's two analysis threads share one GIL, so the cap of 2 does not give twice the
  throughput.

## 11. Known limitations

- Limits and timings are not measured on Render. Render's free CPU share is UNKNOWN.
- Per-client limiting is off by default until the proxy hop count is measured on Render.
  Until then a single visitor can use the whole global allowance and other visitors see 503.
- State is per process: it resets on restart and multiplies across workers or instances.
- A 64 KiB worst-case request still costs several CPU seconds once admitted, and cannot be
  interrupted. At the default rates the global bucket admits at most about one per 16 s
  sustained.
- A distributed attacker can spend the global allowance and make the demo return 503 to
  others. That is the intended trade: the service stays up, and Render's edge handles volume
  floods.
- Rejections cost CPU too (Google SRE).
- A holder of a large IPv6 range (a /48 holds 65,536 /64 prefixes) gets a separate
  per-client bucket for each; only the global bucket limits them together.
- No authentication, so no per-account limits.
- Not a certified or penetration-tested control.
