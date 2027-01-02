# Wallo

Wallo is a personal finance web application, built as a personal project in
active development. It lets users create an account, connect bank accounts through
PSD2/Open Banking with Enable Banking, import Interactive Brokers investment
portfolios in read-only mode via Flex Web Service, synchronize balances and
transactions, categorize transactions, manage budgets, detect recurring
charges, view reports, virtually allocate money to savings goals, and hide
monetary amounts and full IBANs on screen with a header eye toggle stored per
browser.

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
| Categories | Rules, and Claude for the shops that they do not know (optional) |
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
# Generate a random 32+ byte secret with:
#   python -c "import secrets; print(secrets.token_urlsafe(48))"
JWT_SECRET_KEY=
ENABLE_BANKING_APP_ID=aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
ENABLE_BANKING_PRIVATE_KEY_PATH=keys/private.pem
ENABLE_BANKING_ENVIRONMENT=sandbox
ENABLE_BANKING_REDIRECT_URL=https://localhost:3000/banking/callback
ALLOW_REGISTRATION=false
CORS_ORIGINS=http://localhost:3000,https://localhost:3000
```

Docker Compose does not mount `.env` into any container: it interpolates only
the explicit variables listed per service (`backend`, `db`, `roles`, `migrate`,
`nginx`), while `frontend` receives only public settings (`NEXT_PUBLIC_API_URL=/api/v1`).
Outside Docker, set `NEXT_PUBLIC_API_URL` when running the frontend directly on your machine.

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

## Pending movements

When the bank confirms a pending movement, Wallo corrects the one that it has: its
amount, its date and its state. The movement keeps its category if you chose it, and its
links. The same goes for the ones that the bank rejects or cancels.

The only proof that both are the same movement is the reference that the bank gives it in
that account. Without one, or with one that is repeated or contradictory, Wallo does not
guess: it leaves what it has. So a payment without a reference may still count twice, and
reports and budgets still add up the pending and the cancelled ones.

A movement stored without a reference may get one later, if it is the same in everything.
If you chose its category or it is linked to a transfer or a recurring charge, it only
gets the one of a payment that no other could be. Otherwise it stays as it is, and the
log counts it as contradictory each time.

If the bank leaves out the state, the direction, the date or the amount of a movement,
Wallo stores the others and says that it could not update everything. It asks for the
whole history again until nothing is missing. After two tries in a row it only does so
once a day, and meanwhile it keeps asking for the recent movements. The log has the
counts of incomplete (`banking_incomplete_history`) and contradictory movements
(`banking_transaction_conflicts`) of each account, without any of their data.

To see how much this affects a user, without changing anything or asking the bank:

```bash
cd Backend
python -m scripts.diagnose_reconciliation \
  --user 00000000-0000-4000-8000-000000000001 --from 2026-03-01 --to 2026-04-30
```

It prints counts and totals by account, month and currency. With `--account` and
`--answer`, it also says what a synthetic answer of the bank would change.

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

## Categories

A wrong category is worse than none, so Wallo leaves a movement without one when it is
not sure. It takes the first answer of this list:

1. What you have said about that shop or person, in any of your accounts. Their
   expenses and what they pay you are learned apart.
2. The kind of movement that the bank gives: payments to people, cash, fees, income.
3. What you have said about another shop of the same chain.
4. A list of well-known shops, and words that leave no doubt, such as "pharmacy".
5. The profile of the shop: what it sells, according to Claude.
6. The category code of the card payment.

A doubtful answer is only a suggestion. The transactions page starts with those shops,
"Por confirmar", and one answer settles all their movements.

When you correct a movement, Wallo says to whom it applies before you save. For a shop,
to all its movements, also the next ones. For a person, or a shop that sells everything
such as Amazon, only to that movement unless you say otherwise, and "Por confirmar" asks
for them one by one. "Solo este movimiento" teaches nothing. It is the only choice if
the text of the bank does not tell which shop it is.

The categories are in `Backend/app/categories/catalog.py`: what you read, the examples
that the search finds, and which ones come first. `name` is how the code and the
database know each category, so it never changes: to call it something else, change
`label`. "Ocio y Cenas" and "Hogar y Servicios" are from an earlier version. They stay
where they are used, and cannot be chosen again.

Claude is asked once for each new shop, in the background and after the sync, and only
if Wallo has to decide one of its movements. It gets the cleaned name of the shop, and
whether it was a card payment or a direct debit. Nothing else of the movement leaves
Wallo. The only number that a name can have is one of up to three digits in its first
word, because some brands do: any other word with a number is taken away first. In doubt,
the name does not leave either, and you will see that shop in "Por confirmar". That is
when:

- the text looks like a payment to a person, whatever the code of the bank says;
- the name has a word of the name of the account holder;
- the bank wrote an account next to the name, or a masked card or an email address, or
  the first word has more digits than that;
- no word in the name says that it is a business, and it was paid through a terminal for
  small sellers, such as SumUp or Zettle, or it is a bill with two words or more.

There is one case that Wallo cannot tell apart: somebody who works alone and charges in
their own name with an ordinary card terminal looks like any other shop.

The answers are kept for all users and deleted 30 days after the last movement of that
shop is gone.

It needs `MERCHANT_MODEL_API_KEY`, an Anthropic API key. Without it everything else
works, and the unknown shops stay without a category. A year of shops costs a few
cents.

New rules do not change what is already stored until you ask for it. This covers the
booked movements of the connected accounts, except for the transfers and what you have
decided. No movement loses its category. What you undo stays undone until you apply
again.

To look first and then change exactly that, for one user:

```bash
cd Backend
python -m app.categories.lot preview --user you@example.com --out ~/lot.json
python -m app.categories.lot apply ~/lot.json   # Changes it, and says its number
python -m app.categories.history --undo 1       # Gives back what there was
python -m app.categories.quality                # Whether the categories get worse
```

The preview asks nobody and writes nothing in the database. Its file has private data:
it is only for you, and cannot be inside the repository. Take out of it what you do not
want to change. If a movement is different by the time you apply it, nothing changes at
all and you need another preview.

`python -m app.categories.history`, alone or with `--apply`, does it for all the users
at once. It can ask Claude, and decides again when it applies.

The server also writes `quality` in its log once a week, only with counts.

"Vivienda" had both the rent and the furniture. Furniture now has its own category, and
the preview says how many purchases are still in the old place. When there are none, set
`CATEGORY_HOUSING_SPLIT=true` and Wallo calls it "Alquiler e hipoteca".

## Three Ways to Run It in Docker

| | Development | Isolated Demo | Production mode |
| --- | --- | --- | --- |
| File | `docker-compose.yml` | `docker-compose.demo.yml` | `docker-compose.prod.yml` |
| Start | `make up` | `make demo` | `make prod-up` |
| Stop, keeping data | `make down` | `make demo-down` | `make prod-down` |
| Reset data | `docker compose down -v` | `make demo-reset` | Manual volume removal |
| Code | Hot reload, compiled on request | Compiled once, synthetic providers | Compiled once, optimized |
| Database | Volume `wallo_postgres_data` | Volume `wallo-demo_demo_postgres_data` | Volume `wallo-prod_postgres_data` |
| Outbound egress | Standard bridge | **None** (`internal: true` on backend/frontend) | **Backend only** |
| Open ports (`127.0.0.1`) | 3000, 8000, 5432, 6379 (5050 with `make tools`) | 3100 (nginx only) | 3000 (nginx only) |

Use **development** to change code, **isolated demo** to evaluate or test without
`.env` or external connectivity, and **production mode** for personal day-to-day use.
The first visits in development are slow because Next.js compiles each page on demand.

Neither project can touch the images, network, or data of another. Development and
production both use port 3000, the one registered in Enable Banking, so stop one before
starting the other. To run production on another port (everything works except the bank
callback):

```bash
WALLO_PORT=3443 make prod-up                             # Bash
$env:WALLO_PORT=3443; docker compose -p wallo-prod -f docker-compose.prod.yml up -d --build --wait   # PowerShell
```

### Isolated synthetic demo (`make demo`)

`make demo` runs a completely self-contained instance at https://localhost:3100 without
reading `.env` (`--env-file /dev/null` and `WALLO_DISABLE_DOTENV=1`). Both `backend` and
`frontend` live exclusively on `internal: true` networks with zero outbound internet
egress, using synthetic banks, synthetic IBKR Flex portfolios and synthetic ECB rates.

```bash
make demo        # build, migrate, seed synthetic users, wait until healthy
make demo-down   # stop while keeping demo data
make demo-reset  # stop and delete the demo database (only wallo-demo or wallo-demo-*)
```

Two synthetic users are seeded automatically (`demo-a@example.com` and
`demo-b@example.com`; see `Backend/scripts/seed_demo.py` for their demo passwords).
To run a second demo instance in parallel on another port and subnet:

```bash
make demo DEMO_PROJECT=wallo-demo-2 WALLO_DEMO_PORT=3101 WALLO_DEMO_PROXY_NET=10.231.43
```

### Production mode

Before running `make prod-up`, set these **required** variables in `.env` (in addition to
`JWT_SECRET_KEY` or `JWT_SECRET_KEY_FILE` and your banking/investment settings):

- `POSTGRES_PASSWORD`, `MIGRATION_DB_PASSWORD`, `APP_DB_PASSWORD`: three **distinct**
  passwords of at least 24 URL-safe characters (`[A-Za-z0-9_-]`), generated with
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `WALLO_TLS_CERTS_DIR`: host directory **outside the repository** containing
  `localhost.crt` and `localhost.key`. Production enforces `WALLO_TLS_MODE=required` and
  refuses to start if either file is missing or unreadable.

Production separates PostgreSQL privileges into three roles managed automatically before
migrations by the `roles` service (`Backend/scripts/init_db_roles.sql`):

- `wallo`: database administrator used only by `roles`.
- `wallo_migrator`: owns tables and runs Alembic migrations in `migrate` (receives no JWT or bank secrets).
- `wallo_app`: CRUD-only role used by `backend` (cannot `CREATE`, `ALTER`, `DROP`, or `TRUNCATE` tables).

**Upgrading an existing production volume:** PostgreSQL only applies `POSTGRES_PASSWORD`
when creating a brand-new volume. If your `wallo-prod_postgres_data` volume predates
`POSTGRES_PASSWORD`, set the administrator password once before the first `make prod-up`:

```bash
docker compose -p wallo-prod -f docker-compose.prod.yml up -d --wait db
make prod-admin-password
```

Then start or update production mode:

```bash
make down
make prod-up     # docker compose -p wallo-prod -f docker-compose.prod.yml up -d --build --wait
```

Nginx binds strictly to `127.0.0.1:3000` (remote access should go through your own
authorized private channel). `make prod-logs` and `make prod-ps` show its state. Run
`make prod-up` again after changing code: the images contain a compiled copy.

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

On the first run, start the infrastructure first, apply migrations via the dedicated
`migrate` service (which receives only `DATABASE_URL`, never JWT or banking secrets),
and then start the full application:

```bash
docker compose build
docker compose up -d db redis
make migrate
docker compose up -d
```

On later runs, this is usually enough:

```bash
make up
```

After updating the code, rebuild and apply new migrations:

```bash
make migrate
docker compose up -d --build
```

The application will be available on `127.0.0.1` at:

- Frontend: https://localhost:3000
- Backend API: http://localhost:8000
- Swagger UI: http://localhost:8000/docs
- ReDoc: http://localhost:8000/redoc
- pgAdmin: http://localhost:5050, only after setting `PGADMIN_DEFAULT_PASSWORD` in `.env` and running `make tools`

Default pgAdmin email is `PGADMIN_DEFAULT_EMAIL` (defaults to `admin@example.com`);
`PGADMIN_DEFAULT_PASSWORD` has no default and must be set in `.env` before running
`make tools` (development without `make tools` starts normally without it).

To view logs:

```bash
docker compose logs -f backend
docker compose logs -f frontend
```

To stop the services without deleting data:

```bash
make down
```

To stop the services and also delete the PostgreSQL volume:

```bash
docker compose down -v
```

## First Use (Owner Bootstrap)

Public registration is **closed by default** (`ALLOW_REGISTRATION=false`). On a new
database, create the owner account with a single-use bootstrap token (there is no web
screen for bootstrap):

1. Open https://localhost:3000 and accept the local certificate if using development/demo.
2. Issue a one-time bootstrap token from the backend environment:

```bash
# Development:
docker compose exec backend python -m app.auth.bootstrap --ttl-minutes 15
# Production:
docker compose -p wallo-prod -f docker-compose.prod.yml exec backend python -m app.auth.bootstrap --ttl-minutes 15
```

3. Submit `POST https://localhost:3000/api/v1/auth/bootstrap` with the issued `token`,
   `email`, `name`, and a strong `password` (at least 15 characters and at most 72 UTF-8
   bytes). Once initialized, bootstrap is permanently closed even if the last user is deleted.
4. Sign in at https://localhost:3000/login.
5. Go to **Ajustes** or **Conectar banco**, select a bank, and complete the Enable Banking
   authorization flow.
6. When you return to Wallo, the backend verifies the one-time OAuth `state` and
   synchronizes accounts, balances, and transactions.

## Bank Data Updates

- Reloading the page asks the banks for new data when their last complete update is more
  than 15 minutes old. In the app installed on an iPhone, pulling down does the same. After
  an update that failed, it asks again 3 minutes after that one started.
- Signing in asks them however recent the data is, unless they were asked in the last
  3 minutes.
- Opening the app with the session already open, or coming back to its tab, does so when
  they were last asked 2 hours ago or more. The stored figures stay on screen meanwhile.
- The server asks by itself only for the banks that nobody has asked for in a whole day.
- Banks serve at most 4 downloads a day without the user asking for them (PSD2, RTS
  art. 36). Opening the app and the server share that limit. Reloading, signing in and the
  "Actualizar" button do not spend it, as the user is present. When it is not clear that
  the user has just done one of them, it counts as opening the app.
- Wallo counts those 4 for each connection to a bank, in any 24 hours and 10 minutes, also
  when they fail. Renewing the consent keeps what its accounts had already spent.
- After a bank says it accepts no more requests, only the button asks it again within
  6 hours. A later update that works ends that wait.
- The investments are also updated from any section, when there is a newer report.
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
| `make guardia-test` | `python -m tools.guardia.probar` |
| `make permisos-test` | `python -m tools.permisos.probar_permisos` |
| `make infra-test` | `python nginx/probar_infra.py` |
| - | `cd frontend`, then `npm run build` |

### Encrypted Backups (`make copia`)

Backups are encrypted with AES-256-GCM + Scrypt without writing plaintext dumps to disk.
Pass `BACKUP_DB_URL` **only via the environment** (never as a `make` argument):

```bash
# Development database (published on 127.0.0.1:5432):
read -rs BACKUP_DB_URL && export BACKUP_DB_URL
make copia BACKUP_OUT=/outside/the/repo/wallo.copia BACKUP_KEY=/outside/the/repo/wallo.key
```

To restore into an **empty** target database:

```bash
read -rs RESTORE_DB_URL && export RESTORE_DB_URL
python -m tools.copia.copia restore --apply --input /outside/the/repo/wallo.copia --key /outside/the/repo/wallo.key
```

**Backing up production:** `docker-compose.prod.yml` intentionally does not publish port
5432 on the host. Keep port 5432 closed and run `tools.copia.copia` from an ephemeral
container attached temporarily to the `wallo-prod_data` network (mounting only the
backup/key directory outside the repository and passing `BACKUP_DB_URL` via stdin/env
for `db:5432/wallo`), then remove the ephemeral container immediately.

To run the backup/restore self-test against a disposable PostgreSQL cluster:

```bash
WALLO_BACKUP_TEST_PG_URL=postgresql://postgres@127.0.0.1:5432/postgres python -m tools.copia.probar_copia
```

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

`.github/workflows/ci.yml` runs on pull requests, on pushes to `main`, on a weekly
schedule, and on manual dispatch. Four jobs run in parallel without project secrets:

- **`security-guard`:** installs pinned Gitleaks (SHA-256 verified) and scans the full
  commit range and final tree with `tools/guardia/guard.py` plus its synthetic test suite.
  On pull requests, detectors, Gitleaks hashes, and `procedencia.json` are loaded from
  the base branch; because GitHub executes the PR's workflow YAML on `pull_request`
  events, protect `.github/` and `tools/guardia/` externally via repository rulesets /
  CODEOWNERS.
- **`backend`:** runs `pip-audit`, `nginx/probar_infra.py`, `tools.permisos.probar_permisos`,
  `tools.copia.probar_copia`, Alembic migrations without session/bank secrets, and the
  full pytest suite against PostgreSQL 16 and Redis 7 (`WALLO_TEST_POSTGRES_URL`,
  `WALLO_TEST_REDIS_URL`). The suite is split into groups that run at once, each with its
  own database; `nginx/probar_infra.py` checks that no test file is left out or repeated.
- **`backend-image`:** builds the production backend and nginx images from a clean
  checkout, checks that it runs without privileges, and verifies HTTPS redirects.
- **`frontend`:** runs `npm ci`, `npm audit --omit=dev --audit-level=high`, `npm run lint`,
  `npm test`, and `npm run build` under Node 22.

To include PostgreSQL and Redis integration tests locally, set `WALLO_TEST_POSTGRES_URL`
(asyncpg URL of a migrated disposable database) and `WALLO_TEST_REDIS_URL` (disposable
Redis URL). Without those variables, pytest skips only those server-backed cases.

A new push to a pull request cancels its previous run; runs on `main` are never
cancelled. Ruff is not part of CI yet because legacy files have pre-existing findings,
so run `make lint-backend` and `make format-check` locally on modified files.

## Main Environment Variables

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | SQLAlchemy async connection to PostgreSQL for host commands. Docker overrides it per service. |
| `DEV_POSTGRES_PASSWORD` | Optional development database password (defaults to `wallo`). |
| `POSTGRES_PASSWORD` | **Required in production:** database administrator password (24+ URL-safe chars). |
| `MIGRATION_DB_PASSWORD` | **Required in production:** distinct password for `wallo_migrator` (24+ URL-safe chars). |
| `APP_DB_PASSWORD` | **Required in production:** distinct password for `wallo_app` (24+ URL-safe chars). |
| `WALLO_TLS_CERTS_DIR` | **Required in production:** host directory outside the repo with `localhost.crt` and `localhost.key`. |
| `PGADMIN_DEFAULT_PASSWORD` | Required only when starting pgAdmin with `make tools`. |
| `REDIS_URL` | Redis connection for host commands. Docker overrides it to `redis://redis:6379/0`. |
| `JWT_SECRET_KEY` / `JWT_SECRET_KEY_FILE` | **Required:** random 32+ byte signing secret (file takes precedence over env). |
| `ALLOW_REGISTRATION` | Public registration flag (default `false`; use bootstrap for initial setup). |
| `TRUSTED_PROXY_IPS` | Proxies trusted for forwarded client IPs on host; Docker pins nginx's fixed IP. |
| `ENABLE_BANKING_APP_ID` | Application ID in Enable Banking. |
| `ENABLE_BANKING_PRIVATE_KEY_PATH` | Path to the `.pem` key, relative to `Backend/`. |
| `ENABLE_BANKING_ENVIRONMENT` | Usually `sandbox` during development, `demo` in isolated demo. |
| `ENABLE_BANKING_REDIRECT_URL` | Authorized URL where Enable Banking returns the `code`. |
| `BANKING_AUTO_SYNC` | Download new bank data without pressing "Actualizar": every day, when signing in and when opening the app (default `true`). |
| `MERCHANT_MODEL_API_KEY` | Optional Anthropic API key, to find out what the unknown shops sell. Use one of its own, with a low spending limit. |
| `CATEGORY_HOUSING_SPLIT` | Shows "Vivienda" as "Alquiler e hipoteca" (default `false`). Turn it on when no furniture is left in it. |
| `NEXT_PUBLIC_API_URL` | Public backend URL used by the frontend outside Docker. Docker sets it to `/api/v1`. |
| `WALLO_PORT` | Port of production mode on `127.0.0.1` (default `3000`). |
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
