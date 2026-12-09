# Bit 1: Project setup

**Goal:** a project skeleton where any machine (your laptop, CI, a future server) can build it, test it against a real database and get identical results. There's no ledger logic yet. Every later bit depends on this foundation being dependable.

---

## 1. What each file does

```
sika-ledger/
├── manage.py              Django's command-line entry point (runserver, migrate, ...)
├── config/                Project-wide configuration
│   ├── settings.py        All settings, read from environment variables
│   └── urls.py            Maps URLs to views (/health/, /admin/)
├── ledger/                The "ledger" Django app: models, views, logic (filled from Bit 2)
│   └── views.py           The /health/ endpoint
├── tests/                 All automated tests (pytest)
├── compose.yaml           Runs PostgreSQL in Docker
├── requirements.txt       Libraries the service needs to run (pinned versions)
├── requirements-dev.txt   Extra tools for development: pytest, ruff
├── pyproject.toml         Project metadata and tool settings (pytest, ruff)
├── .env.example           Template for local environment variables (committed)
├── .env                   Your local copy of it (NOT committed: listed in .gitignore)
└── .github/workflows/ci.yml   Automated checks on GitHub
```

## 2. Virtual environment and pinned versions

`.venv/` is a **virtual environment**: a private copy of Python's library folder for this project only. Without it, every project on your computer shares one set of libraries, and upgrading Django for one project silently breaks another.

`requirements.txt` lists **exact** versions (`Django==6.1.4`, not just `Django`). If a new Django version comes out tomorrow, your laptop and CI still install the same version. Upgrades happen on purpose, never by accident. This is called **reproducibility**.

## 3. Configuration from the environment

`settings.py` reads values such as the database password and `DEBUG` from **environment variables** instead of having them written in the file. This follows the **Twelve-Factor App** practice: code is the same everywhere, and only the environment changes.

- On your laptop, `.env` provides the values (loaded by `python-dotenv`).
- In CI, the workflow sets them directly.
- On a real server, they would come from a secrets manager.

**Fail loudly.** With `DEBUG` off, there's no fallback secret key: the `env()` helper raises an error and Django refuses to start. That's deliberate. A server that crashes at startup is noticed immediately. A server running with a publicly known secret key looks fine until someone forges a session. `tests/test_settings.py` checks this behaviour.

The secret key and passwords in `.env.example` and `compose.yaml` are for local development only. That's acceptable because they protect nothing real; production secrets never go in the repository (NFR-6).

## 4. Why PostgreSQL even in tests

Many Django tutorials test with SQLite because it needs no setup. We don't, and [ADR-0003](../adr/0003-postgresql-everywhere.md) records why. The ledger's correctness will depend on how PostgreSQL behaves with **row locks, transaction isolation and constraints** (Bits 3 and 4). SQLite behaves differently, so tests could pass on SQLite and fail in reality. The `test_database_is_postgresql` test guards this.

**Docker** runs PostgreSQL in an isolated container, so you don't install it on Windows. Run `docker compose up -d` to start it and `docker compose down` to stop it. Your data survives restarts in the `pgdata` volume. Port 5433 is used on your machine to avoid clashing with any PostgreSQL already on 5432.

## 5. The health endpoint

`GET /health/` returns `{"status": "ok", "database": "ok"}`, or HTTP **503** if the database can't be reached. Load balancers and Kubernetes call endpoints like this every few seconds and stop sending traffic to instances that report unhealthy. It's the first small piece of **operability** (NFR-7).

## 6. How the tests work

- `pytest` finds every `test_*.py` file in `tests/` and runs each `test_*` function.
- Tests marked `@pytest.mark.django_db` get a **separate test database** (`test_sika`), created at the start and destroyed at the end. Each test runs inside a transaction that's rolled back afterwards, so tests can't affect each other.
- `client` is a fake web browser provided by pytest-django; `client.get("/health/")` calls the view without a real server.
- `mock.patch(...)` temporarily replaces the database cursor with one that raises an error. That's **fault injection**: deliberately causing a failure to check that the system handles it. We'll use much more of it in Bits 7 and 12.

Run the tests with:

```
.venv\Scripts\python -m pytest
```

## 7. Linting and formatting

**Ruff** does two jobs:
- `ruff check` finds likely bugs and bad style, such as unused imports or a mutable default argument.
- `ruff format` rewrites code into one consistent style, so code reviews focus on logic, not spacing.

## 8. Continuous integration

`.github/workflows/ci.yml` runs on GitHub's servers on every push. It starts a fresh Ubuntu machine with a PostgreSQL service and installs the pinned dependencies. Then it runs the linter, checks that no database migration was forgotten, and runs the tests. A green tick on GitHub is public evidence that the code works, not just "works on my machine".

---

## Check your understanding

1. Your friend clones the repo, runs `pip install -r requirements.txt`, and gets the same Django version as you, even a year from now. Which file makes that true, and how?
2. Why does the app refuse to start without a secret key when `DEBUG` is off, instead of using a default?
3. Give one concrete reason the tests use PostgreSQL rather than SQLite.
4. What does the `mock.patch` line in `test_health_returns_503_when_database_unreachable` simulate, and why is that useful?
5. Why must `.env` never be committed, while `.env.example` is?
6. **Try it:** stop the database with `docker compose stop postgres`, then run `.venv\Scripts\python manage.py runserver` and open http://127.0.0.1:8000/health/ in your browser. What do you see? Start the database again with `docker compose start postgres` and refresh. Record the result in your journal.
