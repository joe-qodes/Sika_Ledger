# Engineering journal

One entry per bit, newest at the bottom. Each entry records what was built, why, what was learned, and open questions. Write the "My understanding" parts yourself: they're the raw material for interviews.

---

## Bit 0: Foundations (2026-12-08)

**Built:** no code. Requirements (`requirements.md`), invariants, ADR-0001 (double-entry, append-only ledger), ADR-0002 (money as integer pesewas), and the bit roadmap (`../README.md`).

**Why:** the invariants decide the data model, and the data model decides almost everything else. Changing them after writing code is expensive.

**My understanding:** *(answer the five questions at the end of `notes/bit-00-foundations.md` here)*

1.
2.
3.
4.
5.

**Open questions:**
-

---

## Bit 1: Project setup (2026-12-08)

**Built:**
- **Project:** a Django 6.1 project (`config/`) with a `ledger` app.
- **Configuration:** settings read from environment variables. Startup fails if the secret key is missing with `DEBUG` off.
- **Database:** PostgreSQL 17 in Docker Compose (host port 5433).
- **Health check:** a `GET /health/` endpoint that returns 503 when the database is unreachable.
- **Tests:** 12 pytest tests, all passing against real PostgreSQL.
- **Tooling:** pinned dependencies, ruff linting and formatting, and a GitHub Actions CI workflow.
- **Decision:** ADR-0003 (PostgreSQL everywhere, including tests).

**Why:** every later bit needs a reproducible environment, a real database and automated tests from day one.

**Verified:** `pytest` → 12 passed. `ruff check` and `ruff format --check` → clean. `manage.py check` → no issues. Also passed with `DJANGO_DEBUG=false`, as CI runs it.

**Decisions made along the way:**
- **Python 3.15:** kept the installed version. Django 6.1.4, psycopg 3.3.10 and DRF 3.18.3 all install and pass the tests on it.
- **App on the host for now:** the Django app runs directly on Windows for fast feedback, and only PostgreSQL runs in Docker. The app gets a container in a later bit.

**My understanding:** *(answer the six questions at the end of `notes/bit-01-setup.md` here)*

1.
2.
3.
4.
5.
6.

**Open questions:**
-
