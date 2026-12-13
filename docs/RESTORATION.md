# Restoration notes (December 2026)

AsleFlow started in July–August 2025 as a Telegram bot for channel owners. It was abandoned unfinished. In December 2026 it was audited and restored as a stage-1 MVP: a private tool that publishes posts to the owner's own channels.

This page records what was wrong with the prototype, which defects were fixed, and what was removed.

Starting point: the last 2025 commit on `main` (tag `v1`). The `v2` branch from November 2025 only deleted the tree.

## What the audit found

Everything below was found on 2026-12-10 and re-checked during the restoration.

- **Nothing could run as documented.** The setup script wrote `TELEGRAM_BOT_TOKEN`, `REDIS_URL` and a `psycopg2` database URL. The code read `BOT_TOKEN` and `REDIS_HOST/PORT/PASSWORD`, and its async engine rejects `psycopg2`.
- **No migrations.** The last 2025 commit deleted every Alembic revision. The schema could only come from `create_all`.
- **The test suite could not start.** It targeted SQLite, but the models used PostgreSQL-only types. Tests referenced a removed column, and most "integration" tests mocked the database session.
- **Duplicate publishing.** Concurrent tasks shared one database session. On real PostgreSQL, 5 due posts were sent 12 times over 3 cycles: the commit failed after the message was already sent, so the next cycle sent it again.
- **Free money.** "Top up balance" credited any amount without a payment provider, and paid the referrer 10 %.
- **Broken ownership checks.** Posts were authorized through their workflow, so posts created without one could not be opened at all. Channel screens did not check ownership.
- **Unchecked channel rights.** Channels were connected by forwarding a message. The bot never checked that it could post there, or that the user administered the channel.
- **Dialog hijacking.** Menu handlers matched substrings such as "post" or "account" in any state, so text typed inside a dialog could open another screen.
- **Calendar crash.** Scheduling "tomorrow" used `day + 1` and crashed on the last day of a month.
- **Silently broken cache.** The Redis user cache read a removed column, swallowed the error and never cached anything.
- **Silent fake AI.** Without an API key, "AI generation" returned canned template text.
- **Overstated description.** The repository description promised n8n integration, mailings and analytics. None of them existed.
- **Leaked credential.** A hard-coded database URL with a password was committed in 2025. The server it pointed to was decommissioned in December 2026, so the credential no longer opens anything. The CI secret scan now has a rule for this kind of leak.

## What changed

**Kept and repaired:** the overall layout (`bot/`, `db/`, `main.py`), aiogram routers and FSM dialogs, the models (trimmed), the OpenAI client (reworked), ru/en localisation, and the post wizard flow (channel → write or draft with AI → review → schedule).

**Rewritten, with the reason:**

- **The publisher.** The concurrency bug was structural. See [ARCHITECTURE.md](ARCHITECTURE.md#delivery-semantics).
- **The post and channel handlers.** They depended on removed subsystems (subscriptions, quota, workflows), had the ownership and routing bugs above, and kept business logic in handlers where it could not be tested. That logic now lives in `bot/services/crud/`.
- **Tests.** The old suite tested removed features through mocks. The new one runs on real PostgreSQL, builds its schema with the migrations, and drives the real aiogram dispatcher against a fake Telegram HTTP API.

**Removed:**

- balance top-ups;
- referral bonuses;
- plans and subscriptions;
- the free-post quota;
- the workflow wizard (it stored settings that no code read);
- prompt-template, topic, statistics and payment tables;
- the n8n helper methods (never called);
- the setup script.

Automated workflows will be designed again in stage 2, on top of the publisher.

**Added:**

- an operator allowlist;
- channel rights checks with Telegram;
- per-operator time zones and a free-form time parser;
- explicit delivery outcomes, with an operator decision for `unknown` results;
- notifications;
- Alembic revision `0001`;
- Docker images and Compose stacks;
- CI with secret scanning.

## Not carried over

- **Data in the 2025 database.** The new schema starts empty. There was never a production deployment to migrate from.
- **Nothing from the 2025 history was rewritten.** The prototype stays in the history and under the tag `v1`.
