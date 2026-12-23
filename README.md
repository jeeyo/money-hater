# Money Hater — Trip Logger

Money Hater is a self-hosted trip logger that turns travel photos and receipts into a timeline of
places, expenses, and trips.

## Features

- Reconstructs daily stops from photo timestamps, EXIF data, and optional GPS coordinates.
- Matches coordinates to Google Places and analyzes photo content with OpenAI vision models.
- Extracts merchants, totals, and line items from receipts; manual expenses are supported too.
- Tracks spending in multiple currencies, converting each expense at the rate for the day it was
  spent and asking you to confirm it.
- Groups days into optional finished or ongoing trips.
- Exports a trip as one self-contained HTML page — map, days and photos in a single file to send.
- Suggests nearby places to visit while a trip is in progress.
- Supports photo sharing from compatible devices, offline app-shell access, and PWA installation.
- Includes responsive desktop and mobile layouts plus system-aware light and OLED-black themes.

## Screenshots

| Timeline | Trip | Expenses |
| --- | --- | --- |
| ![Day timeline of stops and cash expenses, with photos and spend](docs/screenshots/timeline.webp) | ![Trip detail with days, stops, and route map](docs/screenshots/trip-detail.webp) | ![Expenses converted into the base currency, searchable by description, merchant or place](docs/screenshots/expenses.webp) |

| Add expense | Confirm rate | Trip in progress |
| --- | --- | --- |
| ![Adding an expense with place suggestions](docs/screenshots/add-expense.webp) | ![Confirming the exchange rate for a foreign expense](docs/screenshots/confirm-rate.webp) | ![A trip that is still running, with suggestions for where to go next](docs/screenshots/trip-open.webp) |

| Recommendation | Trips | Sign in |
| --- | --- | --- |
| ![A suggested place, with why it was picked and recent comments](docs/screenshots/recommendation.webp) | ![List of trips the user has created](docs/screenshots/trips.webp) | ![The sign-in form](docs/screenshots/login.webp) |

| Expense summary |
| --- |
| ![Spending summary modal with 7/30-day and to-date totals plus a daily spend chart](docs/screenshots/expense-summary.webp) |

![Desktop layout with a sidebar](docs/screenshots/desktop.webp)

<details>
<summary>Dark mode</summary>

| Timeline | Trip | Expenses |
| --- | --- | --- |
| ![Timeline in dark mode](docs/screenshots/timeline-dark.webp) | ![Trip detail in dark mode](docs/screenshots/trip-detail-dark.webp) | ![Expenses in dark mode](docs/screenshots/expenses-dark.webp) |

| Add expense | Confirm rate | Trip in progress |
| --- | --- | --- |
| ![Adding an expense in dark mode](docs/screenshots/add-expense-dark.webp) | ![Confirming the exchange rate in dark mode](docs/screenshots/confirm-rate-dark.webp) | ![A trip in progress in dark mode](docs/screenshots/trip-open-dark.webp) |

| Recommendation | Trips | Sign in |
| --- | --- | --- |
| ![A suggested place in dark mode](docs/screenshots/recommendation-dark.webp) | ![List of trips in dark mode](docs/screenshots/trips-dark.webp) | ![The sign-in form in dark mode](docs/screenshots/login-dark.webp) |

| Expense summary |
| --- |
| ![Spending summary modal in dark mode](docs/screenshots/expense-summary-dark.webp) |

![Desktop layout in dark mode](docs/screenshots/desktop-dark.webp)

</details>

## Tech stack

- **Backend:** Python 3.11+, FastAPI, SQLAlchemy 2, Alembic
- **Jobs and data:** Procrastinate, PostgreSQL 17, filesystem image storage
- **AI and places:** OpenAI Agents SDK, Google Geocoding and Places APIs
- **Frontend:** React 19, TypeScript, Vite, TanStack Query, Tailwind CSS v4, MapLibre GL

## Local development

### Devcontainer (recommended)

Open the repository in VS Code and choose **Reopen in Container**. The container installs the
dependencies, starts PostgreSQL, applies migrations, and seeds the demo account.

```bash
# API — http://localhost:8000
cd backend && uv run uvicorn app.main:app --reload --host 0.0.0.0

# Worker
cd backend && uv run python -m app.worker.run

# Frontend — http://localhost:5173
cd frontend && npm run dev
```

Sign in with `demo@moneyhater.dev` / `demodemo123`. To recreate the demo data:

```bash
cd backend && uv run python -m app.dev.seed --reset
```

The seeder uses a known password and fabricated data; do not run it against a real environment.

### Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

The frontend runs at <http://localhost:5173> and the API at <http://localhost:8000>. Add API keys
to `.env` to enable image analysis, place matching, and recommendations:

```bash
OPENAI_API_KEY=sk-…
LLM_MODEL=gpt-6-luna   # must support image input
GOOGLE_MAPS_API_KEY=…
```

`LLM_API_KEY` can override `OPENAI_API_KEY`. Without provider or Google Maps credentials, photos
are still organized by their available time and location metadata, but AI and place features are
limited. OpenAI SDK tracing is disabled by default.

## How it works

1. Uploaded images are deduplicated, stored under `MEDIA_ROOT`, and queued for processing.
2. The worker extracts timestamps and optional GPS data and creates thumbnails.
3. A vision model captions and classifies images and turns detected receipts into expenses. It is
   told when and roughly where the photo was taken, so an ambiguous date printed on a receipt is
   read against the day of the photo — and a printed date years away from it is discarded rather
   than filed.
4. Places are looked up from the photo's coordinates; a receipt with no usable fix — a screenshot,
   or a fix taken indoors — is placed by matching the merchant printed on it to a Google place near
   where the user was at the time. "Near" is the photo's own coordinates, else the location the
   browser offered when it was uploaded, else their last stop. The uploader's location is only ever
   used to anchor a name the photo supplies itself: it never becomes the photo's own coordinates,
   and so never moves a map pin or a stop.
5. Nearby images taken within a similar time window are clustered into stops and daily timelines.

Every recorded time (`taken_at`, `spent_at`, a stop's bounds) is the local wall clock where it
happened, stored as-is; see `backend/app/services/localtime.py`. Endpoints that need "now" take a
`tz_offset_minutes` query parameter, including `POST /api/expenses` when no time is sent.

Photos without GPS can join the nearest stop by time or be assigned a place manually. User edits
to dates, places, expenses, and stop names are preserved when the timeline is rebuilt.

Trips are optional ranges bounded by expenses. An ongoing trip has no end expense until it is
closed, and can use the current location, itinerary, local time, web search, and Google Places to
recommend a next stop.

## Money and limits

- Foreign expenses are converted into your base currency using ECB reference rates from
  [Frankfurter](https://frankfurter.dev) (`EXCHANGE_RATE_API_URL`): the rate for the day the money
  was spent, falling back to today's if that day cannot be fetched. Converted expenses wait for you
  to confirm the rate; accepting the suggested one keeps it an "api" rate, typing one makes it
  "manual".
- Moving a foreign expense to another day, on the expense or on its receipt photo, looks up that
  day's rate again. A rate you typed or accepted is kept.
- Changing the base currency in Settings re-converts every existing expense and sends foreign spend
  back for review.
- `DAILY_ANALYSIS_CAP` counts calls to the vision model (one row per call, so re-analysing a photo
  counts each time); `DAILY_RECOMMENDATION_CAP` limits suggestion runs.
- With `COOKIE_SECURE=true` the app refuses to start on the default `JWT_SECRET`.

## Tests and checks

```bash
cd backend && uv run pytest   # exchange-rate lookups are stubbed; no network needed
cd backend && uv run ruff check .
cd frontend && npm run typecheck
cd frontend && npm test
cd frontend && npm run build
```

## Deployment

See [deploy/README.md](deploy/README.md) for the Kubernetes and CloudNativePG setup, or start from:

```bash
kubectl apply -k deploy/
```
