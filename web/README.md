# web/: the frontend source

The two pages the server sends are built here by [Vite](https://vite.dev) and committed
in `frontend/app/`:

| Page | Entry | Built | Served at |
| --- | --- | --- | --- |
| The validator (dashboard, SQL review, consequence map, history, observed performance, lock diagnostics, settings) | `index.html` → `src/app/main.tsx` (React) | `frontend/app/index.html` | `/`, and `/demo` |
| The homepage (static-only mode, or `MDV_HOMEPAGE_PREVIEW=1`) | `home.html` → `src/home/home.ts` (no framework) | `frontend/app/home.html` | `/` in static-only mode |

Their scripts and stylesheets are hashed files in `frontend/app/assets/`
(`/static/app/assets/`). Images that are not part of the build (favicon, homepage
screenshots, the fish) stay in `frontend/assets/`.

Because the build is committed, nothing else needs Node: the server, the Python tests,
and the packaged apps use the files as they are. CI (`ci.yml`, job
*Frontend build is current*) rebuilds from this folder and the lockfile and fails if
the result differs from what is committed.

That includes Dependabot's npm pull requests: when a bump changes the output, check out
the pull request's branch, run `npm ci` and `npm run build` here, and commit
`frontend/app/` to it.

## Working on it

Node 24 and npm, then:

```powershell
cd web
npm ci            # exactly the versions in package-lock.json
npx tsc -b        # type check
npm test          # unit tests in web/tests, with Node's built-in runner (no extra package)
npm run build     # type check, then each page into ../frontend/app/; commit it with the change
```

`npm test` runs the TypeScript source directly (Node 24 strips the types), so a module the
tests import uses `.ts` in its relative imports (`allowImportingTsExtensions` is on for
that) and imports other modules as types only. The fixtures in `web/tests/fixtures` are
real `/api/validate` responses.

For live editing, run the backend from this checkout on 8422 and Vite's dev server:

```powershell
uvicorn backend.main:app --host 127.0.0.1 --port 8422
cd web; npx vite   # http://127.0.0.1:5173/static/app/ , /api proxied to 8422
```

Then build and commit `frontend/app/` before opening a pull request.

## Background colour

`app/AmbientLight.tsx` with `styles/ambient.css`: three full-window colour washes (warm,
violet, teal; the colours are `--glow-a` to `--glow-c` in `styles/tokens.css`) that
crossfade over 60 seconds.

- Only `opacity` is animated, so each wash is painted once and the compositor does the
  rest. Do not add `backdrop-filter` to a surface: it would be redone on every frame.
- **Pause background motion** in the sidebar stops it, and the choice is remembered.
  Under `prefers-reduced-motion` there is no animation, only a still blend. It is hidden
  in print and in forced-colour modes.
- `web/tests/ambient.test.mjs` checks these rules and that page text keeps a 4.5:1
  contrast on the strongest tint of each colour. Run it after changing a colour.

## Homepage motion

The first picture is the application, rebuilt inside a shadow root (`src/home/replica.ts`)
from its own stylesheets (`src/styles/`) and from screens captured off the running
application (`src/home/appScreens.ts`). `src/home/editor.ts` types a generated statement
(`src/home/sqlSamples.ts`), shows the review the validator gives that kind of statement and
opens the other screens. It makes no requests. The homepage takes the application's stylesheets as they are now but
its screens as captured, so after changing the application's code run one command and commit
what it writes:

```sh
npm run capture
```

`tests/screens.test.mjs` fails until that is done.

Without script or under reduced motion a screenshot stays instead. There is no pause
control, so visitors without the reduced motion setting cannot stop the movement
(WCAG 2.2.2). The other pictures use `.anim` layers placed over their images in
percentages; update those in `home.html` and `home.css` if an image changes.

## Source layout

```text
src/
  app/           shell: App, Sidebar, TopBar, AmbientLight, UpdateNotice, heartbeat, update rules
  api/           requests: http.ts (JSON + errors), local.ts (/api/*, Local Mode only),
                 connector.ts (127.0.0.1:8765, company targets only), messages.ts
  types/         response shapes from the server (review, diagnostics)
  features/
    connection/  Local login, connector pairing, approved targets, database discovery
    review/      SQL editor, result, statement detail; reviewText.ts holds every sentence
    dashboard/   the current review at a glance, with recent reviews
    history/     the reviews made in this window (memory only)
    diagnostics/ observed performance and lock waits (one shared snapshot mechanism)
  shared/        environment (demo flag, local server), storage, theme, icons, SQL colouring
  styles/        tokens, base, ambient light, controls, shell, one file per view
  home/          the homepage's script and stylesheet (shares the tokens)
```

Rules the tests hold this code to (`tests/test_frontend_*.py`, `test_homepage.py`,
`test_update_check.py`, `test_public_demo.py`):

- Company (remote) work goes only to the connector, by approved `target_id`; the public
  `/api/*` routes are called only from `api/local.ts`, for MySQL on this computer.
- The connector session comes only from explicit pairing and lives in memory.
- Browser storage holds only per-viewer conveniences (theme, ambient light,
  update versions, this season's snowfall choice, dismissed New Year, the Settings preferences and a
  short list of error codes), through `shared/storage.ts`. Never a login, token, SQL or
  database name.
- A database is used only if it came from discovery for this target, login and session.
- Messages for stable server codes are fixed text (`api/messages.ts`, `reviewText.ts`).
- Copy review summary (`features/review/copySummary.ts`) is built from listed fields and
  known wording only. It never copies the SQL, parser messages, reasons, or table, column,
  index, database, host or login values, and it is offered only for a current result.
  `web/tests` and `tests/test_frontend_copy_summary.py` hold it to that.
- In static-only mode the page offers no connection, diagnostics, heartbeat or update
  check; the server refuses them whatever the page does.

## Why this stack

- **React + TypeScript**: the workspace has real shared state (one connection used by
  review, diagnostics and the dashboard; async flows that must discard stale results).
  Typed components and modules replaced a 2,600-line script and its DOM wiring.
- **Vite**: a static build with hashed file names, no server at runtime. FastAPI keeps
  serving the files under its existing CSP (`default-src 'self'`); nothing was relaxed.
- **Cloudscape, selectively**: only its Select (target and database lists: keyboard,
  filtering, screen-reader behaviour), themed through its supported tokens
  (`shared/cloudscapeTheme.ts`), never its internal classes. Its base stylesheet without
  the embedded font is used, because the CSP refuses `data:` fonts.
- **No CSS framework or animation library**: tokens and plain CSS cover the design;
  motion is CSS transitions and keyframes, all off under `prefers-reduced-motion`.
- **The homepage has no framework**: it is static content; it shares the tokens and base
  styles, which is all it needs to look like the product.

Costs, stated plainly: the validator's script is about 1.2 MB (270 KB gzipped), most of
it React and Cloudscape (including its runtime theming); the build output is committed,
so a frontend change also changes `frontend/app/`.
