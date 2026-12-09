# ADR-0003: Use PostgreSQL in every environment, including tests

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

Django can run tests against SQLite with no setup, which is faster to start. But the ledger's correctness depends on database behaviour that differs between engines: row-level locking (`SELECT … FOR UPDATE`), transaction isolation levels, deferred constraints and concurrent writers. SQLite locks the whole database file for writes and doesn't support the same isolation semantics.

## Decision

PostgreSQL 17 is the only supported database. Development runs it with Docker Compose; CI runs it as a GitHub Actions service container. A test (`test_database_is_postgresql`) fails if the suite runs against anything else.

## Consequences

- **Good:** tests exercise the same locking and constraint behaviour as production, so concurrency bugs (Bit 4) are caught rather than hidden.
- **Good:** PostgreSQL-specific features (check constraints, partial indexes, `SERIALIZABLE` isolation) can be used freely.
- **Cost:** Docker must be running to run the tests. A first run takes a few extra seconds to create the test database.

## Alternatives considered

- **SQLite for tests, PostgreSQL in production:** rejected, because it gives false confidence exactly where this project needs real confidence.
- **Installing PostgreSQL natively on Windows:** works, but is harder to reproduce on other machines and in CI than a pinned Docker image.
