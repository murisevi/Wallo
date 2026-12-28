# Wallo

Wallo is a personal finance web application, built as a personal project in
active development. It lets users create an account, connect bank accounts through
PSD2/Open Banking with Enable Banking, import Interactive Brokers investment
portfolios in read-only mode via Flex Web Service, synchronize balances and
transactions, categorize transactions, manage budgets, detect recurring
charges, view reports, and virtually allocate money to savings goals.

## Stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js 16, React 19, TypeScript, Tailwind CSS, TanStack Query |
| Backend | FastAPI, Python 3.12, SQLAlchemy async, Pydantic v2, Alembic |
| Database | PostgreSQL 16 |
| Cache | Redis 7, optional but included in Docker |
| Open Banking | Enable Banking |
| Exchange rates | European Central Bank daily reference rates (no key needed) |
| Investments | Interactive Brokers Flex Web Service (`ibflex`), Tiingo (optional benchmark) |
| Local development/deployment | Docker Compose, nginx, pgAdmin (optional) |

## Requirements

To run the full application with Docker:

- Docker Desktop or Docker Engine with Docker Compose.
- An Enable Banking sandbox application if you want to test an actual banking
  connection.

For development without Docker, you will also need:

- Python 3.12 or later.
- Node.js 22 or later.
- npm.

## Initial Setup

Clone the repository and create your environment file:

```bash
git clone https://github.com/murisevi/Wallo.git
cd Wallo
cp .env.example .env
```

On Windows PowerShell, if `cp` is not available:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and review these values:

```env
JWT_SECRET_KEY=put-a-long-random-secret-here
ENABLE_BANKING_APP_ID=your-application-id
ENABLE_BANKING_PRIVATE_KEY_PATH=keys/private.pem
ENABLE_BANKING_ENVIRONMENT=sandbox
ENABLE_BANKING_REDIRECT_URL=https://localhost:3000/banking/callback
CORS_ORIGINS=http://localhost:3000,https://localhost:3000
```

In Docker the frontend always calls the API through nginx (`/api/v1`), so
`NEXT_PUBLIC_API_URL` only matters when you run the frontend on your machine.

The Enable Banking `.pem` private key must be stored at:

```text
Backend/keys/private.pem
```

The path in `.env` is relative to the backend, so the recommended value is
`keys/private.pem`. Never commit this key to the repository.

## Configure Enable Banking

1. Open the Enable Banking dashboard and create an application in sandbox mode.
2. Copy the Application ID into `ENABLE_BANKING_APP_ID`.
3. Download the `.pem` private key and save it as `Backend/keys/private.pem`.
4. Register this redirect URL for the Docker setup:

```text
https://localhost:3000/banking/callback
```

The nginx container uses HTTPS with a self-signed certificate for localhost. The
browser will show a security warning the first time; accept it only for local
development.

## Configure Investments (Interactive Brokers)

The **Inversiones** section (`/investments`) imports your Interactive Brokers
portfolio in **read-only mode** via the Flex Web Service (daily close data, no
trading or money-movement permissions). It computes time-weighted and
money-weighted returns (TWR/MWR), risk metrics (volatility, Sharpe, Sortino,
Calmar, VaR 95 %, drawdowns), benchmark comparison against MSCI World (`URTH`
via Tiingo), asset/currency/country allocation, dividends and costs, activity
history, rule-based insights, and unified net worth on the main dashboard.

### 1. Generate the encryption key

Flex tokens are stored encrypted with Fernet. Generate a key and set
`INVESTMENTS_ENCRYPTION_KEY` in `.env`:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 2. Create the Flex Query and token in Client Portal

1. Sign in to Interactive Brokers **Client Portal** and open **Performance &
   Reports → Flex Queries** (*Rendimiento e informes → Consultas Flex*).
2. Under **Flex Web Service Configuration** (gear icon), enable the service and
   click **Generate A New Token** with 1-year expiry and an empty IP field.
   Store the token securely and note its expiration date.
3. Create an **Activity Flex Query** named `Wallo` with format **XML**, period
   **Last 365 Calendar Days**, date format `yyyyMMdd`, time format `HHmmss`,
   date/time separator `;`, **Include Currency Rates: Yes**, **Display Account
   Alias in Place of Account ID: No**, and **Breakout by Day: No**. Select:
   - **Account Information**: Account ID, Account Alias, Currency, Account
     Type, Date Opened (exclude personal fields such as name or email).
   - **Net Asset Value (NAV) Summary in Base**: Select All.
   - **Change in NAV**: Select All (includes TWR).
   - **Open Positions**: Summary + Select All.
   - **Trades**: Execution + Select All.
   - **Cash Transactions**: Detail (all types) + Select All.
   - **Transfers**: Select All.
   - **Open Dividend Accruals**: Select All.
4. Save each section, save the query, copy the **Query ID** from the `(i)` icon,
   and enter the token and Query ID in `/investments`.

Keep **Cash Transactions** and **Transfers** selected even when there are no
flows. Wallo accepts empty sections but rejects reports that omit either one
or drop previously selected sections. A replacement query must cover the same
accounts in the same base currency. If it does not, Wallo keeps the previous
portfolio and reports the mismatch.

You can verify a query from the terminal without storing or printing sensitive
data:

```bash
cd Backend
python -m scripts.check_flex_query
```

### 3. Demo mode (sandbox)

To develop or demonstrate the section without connecting a real Interactive
Brokers account, set:

```env
IBKR_FLEX_ENVIRONMENT=sandbox
```

In `sandbox` mode, Wallo generates a deterministic multi-year portfolio and
matching benchmark locally without making external requests (any numeric token
of 10–64 digits and numeric Query ID are accepted).

## Accounts in Several Currencies

Accounts and movements keep their original currency. Totals, budgets and reports
are in euros, converted with the daily reference rates of the European Central
Bank: each movement with the rate of its day, or the last one before it on
weekends and holidays, and each balance with the latest rate.

The backend downloads the rates when it starts and checks for new ones every six
hours. If the ECB does not answer, it goes on with the stored ones. Money in a
currency without a rate is left out of the totals, and the app says so.

## Transfers between Own Accounts

Money that you move between your own accounts is neither an expense nor an income, so
reports and budgets leave it out. The movements stay in the list, and the balances do
not change.

Wallo links the two halves only with a proof that the money is yours: both name you as
the other party, or one does and they share a reference. The name must be exactly the
one of the account. An equal amount on close days is not enough, and without a proof
the movements keep counting. It does it after each sync, and never asks.

Topping up Revolut with a card names nobody, and paying a friend through a Revolut link
looks the same in the bank of the card. So Wallo learns which account each card takes
the money from: it needs two top-ups that match, and links both from the second one.

The list shows a transfer with its two banks instead of a category. In its details,
"No es un traspaso" undoes it, and Wallo does not link those movements again (if it was
a top-up, it also trusts that card less). "Es un traspaso" links by hand what Wallo has
missed. Reports say how much they leave out.

Banks do not give the balance of the savings that Revolut keeps apart, "Cuenta
Remunerada" and "Fondos monetarios flexibles". Wallo recognises what goes there and
comes back, works out the balance, and shows it among the accounts. It does not know
the interests: "Corregir saldo" sets the balance that Revolut shows.

To see or change all the links at once:

```bash
cd Backend
python -m app.transfers.backfill           # Shows what it would link
python -m app.transfers.backfill --apply   # Links it
python -m app.transfers.backfill --undo    # Removes the links that Wallo made
```

## Two Ways to Run It in Docker

| | Development | Production mode |
| --- | --- | --- |
| File | `docker-compose.yml` | `docker-compose.prod.yml` |
| Start | `make up` | `make prod-up` |
| Stop, keeping the data | `make down` | `make prod-down` |
| Code | Hot reload, compiled on request | Compiled once, optimized |
| Database | Volume `wallo_postgres_data` | Volume `wallo-prod_postgres_data` |
| Open ports | 3000, 8000, 5432, 6379 (and 5050) | 3000 |

Use development to change code, and production mode to use the application or to
measure how fast it is. The first visits in development are slow because Next.js
compiles each page when it is opened.

Neither can touch the images, network, or data of the other. Both use port 3000,
the one registered in Enable Banking, so stop one before starting the other. To
have both at once, start production mode on another port; everything works except
the return from the bank:

```bash
WALLO_PORT=3443 make prod-up                             # Bash
$env:WALLO_PORT=3443; docker compose -f docker-compose.prod.yml up -d --build --wait   # PowerShell
```

### Production mode

```bash
make down
make prod-up     # docker compose -f docker-compose.prod.yml up -d --build --wait
```

It reads the same `.env` and `Backend/keys/`, applies the pending migrations, and
returns once every service answers at https://localhost:3000. `make prod-logs` and
`make prod-ps` show its state. Run `make prod-up` again after changing code: the
images contain a copy of it.

The categorization model has its own volume, `wallo-prod_model_data`, so an update
keeps what it learned. The volume is filled from `Backend/data/models/` only when it
is created. To start again from those files, run `make prod-down`, then
`docker volume rm wallo-prod_model_data`, then `make prod-up`.

Its database starts empty. To **replace the production-mode database** with a
trusted development copy, stop the development app first (`make down`). Run the
whole block in Bash from the repository root with the default Compose project
names. Allow disk space for both databases in the production volume.

```bash
(
  set -euo pipefail
  prod() { docker compose -p wallo-prod -f docker-compose.prod.yml "$@"; }
  db() { prod exec -T db "$@"; }
  docker compose -p wallo up -d --wait db
  prod up -d --wait db
  stage=wallo_import_$$
  previous=wallo_before_$(date -u +%Y%m%d_%H%M%S)
  db createdb -U wallo "$stage"
  trap 'db dropdb -U wallo --if-exists "$stage"' EXIT
  docker compose -p wallo exec -T db pg_dump -U wallo -Fc wallo |
    db pg_restore -U wallo --exit-on-error --single-transaction -d "$stage"
  db psql -X -U wallo -d "$stage" -v ON_ERROR_STOP=1 -c 'SELECT count(*) FROM users'
  test -n "$(db psql -X -U wallo -d "$stage" -Atc 'SELECT version_num FROM alembic_version')"

  prod stop backend redis
  db psql -X -U wallo -d postgres -v ON_ERROR_STOP=1 --single-transaction \
    -c "ALTER DATABASE wallo RENAME TO $previous" \
    -c "ALTER DATABASE $stage RENAME TO wallo"
  trap - EXIT
  echo "Previous database retained as $previous"
  prod up -d --build --wait
)
```

The import is checked in a separate database before the switch. If either rename
fails, PostgreSQL rolls back both and the app stays stopped. After a successful
switch, verify the app before retiring the previous database. It contains private
financial data and shares the same volume, so keep an independent backup as well.

This is meant for your own machine. To expose it on the Internet you would also
need a real certificate, a database password of your own, and backups.

## Development Setup with Docker

On the first run, start the infrastructure first, apply migrations, and then
start the full application:

```bash
docker compose build
docker compose up -d db redis
docker compose run --rm backend alembic upgrade head
docker compose up -d
```

On later runs, this is usually enough:

```bash
docker compose up -d
```

After updating the code, build again and apply the new migrations:

```bash
docker compose up -d --build
docker compose exec backend alembic upgrade head
```

The application will be available at:

- Frontend: https://localhost:3000
- Backend API: http://localhost:8000
- Swagger UI: http://localhost:8000/docs
- ReDoc: http://localhost:8000/redoc
- pgAdmin: http://localhost:5050, only after `make tools`

Default pgAdmin credentials:

```text
Email: admin@wallo.com
Password: admin
```

To view logs:

```bash
docker compose logs -f backend
docker compose logs -f frontend
```

To stop the services without deleting data:

```bash
docker compose --profile tools down
```

To stop the services and also delete the PostgreSQL volume:

```bash
docker compose down -v
```

## First Use

1. Open https://localhost:3000.
2. Accept the local certificate if the browser asks you to.
3. Register a user.
4. Sign in.
5. Go to the bank connection option.
6. Select a sandbox bank, usually BBVA or Mock ASPSP depending on your Enable
   Banking account.
7. Complete the authorization flow.
8. When you return to Wallo, the backend will synchronize accounts, balances,
   and transactions.

## Bank Data Updates

- The server downloads new data early every day (04:00 UTC). If it was off at that
  time, it does so when it starts.
- Opening the app, or coming back to its tab, asks for new data when what is stored is
  more than 2 hours old. The stored figures stay on screen meanwhile.
- Banks serve at most 4 downloads a day without the user asking for them (PSD2, RTS
  art. 36). Both of the above share that limit.
- The "Actualizar" button always asks the bank, as the user is present.
- Banks give access for a limited time, 180 days at most. The dashboard warns 14 days
  before it ends, and "Renovar" gives access again and keeps the accounts, movements and
  categories.

## Local Development Without Running the Full App in Docker

You can use Docker only for PostgreSQL and Redis, and run the backend/frontend
on your machine.

### 1. Start PostgreSQL and Redis

```bash
docker compose up -d db redis
```

### 2. Backend

From another terminal:

```bash
cd Backend
python -m venv .venv
```

Activate the virtual environment:

```bash
# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# macOS/Linux
source .venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements-dev.txt
```

Apply migrations and start FastAPI:

```bash
alembic upgrade head
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### 3. Frontend

From another terminal:

```bash
cd frontend
npm install
npm run dev
```

The local Next.js frontend listens on:

```text
http://localhost:3001
```

If you use this mode without nginx, adjust `.env` so the backend accepts the
frontend origin and Enable Banking redirects back to the correct port:

```env
ENABLE_BANKING_REDIRECT_URL=http://localhost:3001/banking/callback
CORS_ORIGINS=http://localhost:3001,http://localhost:3000,https://localhost:3000
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
```

You must also register `http://localhost:3001/banking/callback` as a redirect
URL in Enable Banking if you are going to test the bank connection in this mode.

## Useful Commands

Fast checks, for feedback while editing. They do not replace the full checks:

| From the repo root | Without `make` |
| --- | --- |
| `make test-backend-fast T=tests/goals` | `cd Backend`, then `pytest tests/goals` |
| `make typecheck-fast` | `cd frontend`, then `npm run typecheck:fast` |

`T` accepts any pytest path or test ID, relative to `Backend/`. The fast type
check reuses a cache in `node_modules/.cache/tsc/` and does not regenerate the
Next.js route types.

Full checks, before considering a change done:

| From the repo root | Without `make` |
| --- | --- |
| `make test-backend` | `cd Backend`, then `pytest tests/ -v --cov=app` |
| `make lint-backend` | `cd Backend`, then `ruff check app/ tests/` |
| `make format-check` | `cd Backend`, then `ruff format --check app/ tests/` |
| `make test-frontend` | `cd frontend`, then `npm test` |
| `make typecheck` | `cd frontend`, then `npm run typecheck` |
| `make lint-frontend` | `cd frontend`, then `npm run lint` |
| - | `cd frontend`, then `npm run build` |

`make -k lint` runs both linters and the format check without modifying files,
and shows every report even if one fails. `make format` applies the
Ruff fixes and formatting to the backend sources.

These `make` targets run on your machine, not in Docker, because the images do
not include the test tools. Activate the backend virtual environment first or
pass an absolute path with `PYTHON=/path/to/python`. Relative interpreter
paths resolve from `Backend/`.

The frontend tests use the test runner included in Node.js 22 and cover the session
and the data cache: that a user never sees data of another one, what happens when a
token expires, and which errors are tried again. Performance is measured with the
scripts in `Backend/scripts/perf/` and `frontend/tests/perf/` against a synthetic
database.

Migrations, from `Backend/`:

```bash
alembic upgrade head
```

Docker:

```bash
docker compose ps
docker compose logs -f backend
docker compose logs -f frontend
docker compose run --rm backend alembic current
docker compose run --rm backend alembic upgrade head
```

## Continuous Integration

`.github/workflows/ci.yml` runs on pull requests, on pushes to `main`, and on
manual dispatch. Three jobs run in parallel without project secrets.

- The backend runs Alembic on a disposable PostgreSQL 16 database, then runs
  pytest under Python 3.12. Most tests use in-memory SQLite. The bank refresh
  concurrency tests use two PostgreSQL sessions to exercise real row locks.
- The production backend image builds from a clean checkout and checks that
  the unprivileged user can write to `data/models`.
- The frontend runs `npm ci`, `npm run lint`, `npm test` and `npm run build`
  under Node 22. The build also type-checks.

To include the bank concurrency tests locally, set `WALLO_TEST_POSTGRES_URL`
to the asyncpg URL of a dedicated test database migrated to Alembic head.
Without that variable, pytest skips those cases.

A new push to a pull request cancels its previous run; runs on `main` are never
cancelled. Ruff is not part of CI yet because the code base has existing
findings, so run `make lint-backend` and `make format-check` locally.

## Main Environment Variables

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | SQLAlchemy async connection to PostgreSQL. Docker overrides it to use `db`. |
| `REDIS_URL` | Redis connection. Docker overrides it to use `redis`. |
| `JWT_SECRET_KEY` | Secret used to sign JWT tokens. Always change it outside demos. |
| `ENABLE_BANKING_APP_ID` | Application ID in Enable Banking. |
| `ENABLE_BANKING_PRIVATE_KEY_PATH` | Path to the `.pem` key, relative to `Backend/`. |
| `ENABLE_BANKING_ENVIRONMENT` | Usually `sandbox` during development. |
| `ENABLE_BANKING_REDIRECT_URL` | URL where Enable Banking returns the `code`. |
| `BANKING_AUTO_SYNC` | Download new bank data early every day (default `true`). |
| `NEXT_PUBLIC_API_URL` | Public backend URL used by the frontend outside Docker. Docker sets it to `/api/v1`. |
| `WALLO_PORT` | Port of production mode (default `3000`). |
| `CORS_ORIGINS` | Origins allowed by FastAPI, separated by commas. |
| `INVESTMENTS_ENCRYPTION_KEY` | Fernet key used to encrypt stored IBKR Flex tokens. Required to connect a broker. |
| `IBKR_FLEX_ENVIRONMENT` | `production` for real IBKR accounts, or `sandbox` for the deterministic demo portfolio. |
| `IBKR_BACKFILL_MAX_YEARS` | Maximum years of historical Flex statements to backfill (default `5`). |
| `TIINGO_API_TOKEN` | Optional Tiingo API token for adjusted benchmark closes; omitted hides benchmark comparison. |
| `INVESTMENTS_BENCHMARK_SYMBOL` | Benchmark ETF ticker (default `URTH`, MSCI World). |
| `INVESTMENTS_RISK_FREE_RATE` | Annual risk-free rate fraction used in Sharpe/Sortino/alpha (default `0.02`). |

## Troubleshooting

If the backend starts but cannot connect to Enable Banking:

- Check that `ENABLE_BANKING_APP_ID` exists in `.env`.
- Check that `Backend/keys/private.pem` exists.
- Check that `ENABLE_BANKING_PRIVATE_KEY_PATH=keys/private.pem`.
- Review `docker compose logs -f backend`.

If the banking flow returns with an error:

- Confirm that the redirect URL registered in Enable Banking exactly matches
  `ENABLE_BANKING_REDIRECT_URL`.
- In Docker, use `https://localhost:3000/banking/callback`.
- In development without nginx, use `http://localhost:3001/banking/callback`.

If the frontend cannot call the backend:

- Check `NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1`.
- Check that `CORS_ORIGINS` includes the origin where you open the frontend.
- Review the browser console and backend logs.

If the database is empty or tables are missing:

```bash
docker compose run --rm backend alembic upgrade head
```

If you want to completely reset the local database:

```bash
docker compose down -v
docker compose build
docker compose up -d db redis
docker compose run --rm backend alembic upgrade head
docker compose up -d
```

## Security

Do not commit:

- `.env`
- `.pem` keys
- tokens
- bank credentials
- database dumps containing real data

The `.gitignore` file already excludes sensitive files and local project
planning documents.

## License

This is a personal project. It does not include a license for external use by
default.
