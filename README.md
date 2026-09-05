# AsleFlow

A private Telegram bot that publishes posts to your own Telegram channels. You write a post or have an LLM draft it, review it, and schedule it. The bot sends it and tells you what happened, and it never silently posts twice.

## Status

Stage 1 (December 2026), restored from an unfinished 2025 prototype ([what changed](docs/RESTORATION.md)).

**Works today:**
- connecting Telegram channels, with the bot's and the operator's rights checked through Telegram;
- writing posts, or drafting them with any OpenAI-compatible Chat Completions API;
- editing and scheduling in the operator's time zone;
- background publishing with explicit delivery outcomes and result notifications;
- English and Russian interface.

**Not done yet:**
- Telegram channels only, plain text only;
- no media;
- no automated workflows (planned for stage 2).

Verified with the test suite and a Docker Compose smoke run. It has not yet been run against a real bot token or LLM key, and it is not deployed anywhere.

## Why it is interesting

- **Honest delivery semantics.** Telegram offers no idempotency key, so the bot does not claim exactly-once. A post is sent automatically at most once. Results that might have gone through (timeouts, 5xx, a crash mid-send) become `unknown`, and the operator decides. The rules are in [`delivery.py`](bot/services/publishing/delivery.py), explained in [ARCHITECTURE.md](docs/ARCHITECTURE.md#delivery-semantics) and covered by [`test_publisher.py`](tests/test_publisher.py).
- **Safe concurrent publishing.** Posts are claimed with `FOR UPDATE SKIP LOCKED` and a fencing token, and the attempt is logged before the request goes out. In the test, four publishers over 30 posts send exactly 30 messages; with the row lock removed, the same test sends 51 (`test_concurrent_publishers_send_each_post_exactly_once`).
- **Tests against real infrastructure behaviour.** Every test runs on PostgreSQL with the schema built by Alembic, and `alembic check` guards against drift. The bot talks HTTP to a [fake Telegram Bot API](tests/fake_telegram.py), so aiogram's real error mapping is exercised. The fake can create a message and then lose the answer: the exact ambiguous case.
- **Least trust.**
  - The bot is private: an allowlist, private chats only, fail-closed configuration.
  - Every query is scoped to the operator.
  - Channel rights come from `getChatMember`, not from the client. Posts for a channel that failed its rights check are never sent.
  - Values substituted into messages are HTML-escaped by default.

## Architecture

```mermaid
flowchart LR
    op([Operator]) --> dp[aiogram dispatcher]
    dp --> svc[posts · channels · AI client]
    svc --> pg[(PostgreSQL)]
    dp <--> redis[(Redis: dialog state)]
    svc --> llm[LLM API]
    pub[Publisher loop] --> pg
    pub --> tg[Telegram Bot API]
    pub -- results --> op
```

- **The dispatcher** serves the operators' chats through a middleware chain: allowlist, database session, user, language.
- **The publisher** runs in the same process. Each post is claimed, sent and finalized in short transactions; no transaction stays open during a network call.
- **PostgreSQL** holds everything durable. **Redis** holds only unfinished dialogs.

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Requires Docker with Compose v2.

```sh
git clone https://github.com/wise-dream/AsleFlow.git && cd AsleFlow
cp .env.example .env   # set BOT_TOKEN, ALLOWED_USER_IDS, POSTGRES_PASSWORD, REDIS_PASSWORD
docker compose up -d --build
docker compose logs -f bot
```

Then open the bot in Telegram, send `/start`, and add a channel under **📢 Channels**. To enable AI drafting, set `OPENAI_API_KEY` (and optionally `OPENAI_MODEL` or `OPENAI_BASE_URL`) in `.env`. Every setting is listed in [`.env.example`](.env.example).

## Development and tests

```sh
# full suite on a throwaway PostgreSQL, same image as CI
docker compose -f compose.test.yaml run --rm --build tests

# or locally (Python 3.12, a PostgreSQL you can create databases in)
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql+asyncpg://USER:PASS@localhost:5432/asleflow_test pytest
ruff check . && ruff format --check .
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs:
- ruff;
- the tests on a PostgreSQL service;
- the image build and compose validation;
- gitleaks on the working tree and on each pull request's commits.

## Limitations

- Telegram channels only. Posts are plain text; there is no media and no formatting yet.
- Delivery is at most once. An `unknown` result needs a person to check the channel, because the Bot API cannot read channel history.
- Polling must run as a single instance. Extra publisher instances would be safe, but they are not split into a separate service yet.
- Operators are a flat allowlist with no roles. Each operator sees only their own channels and posts.
- The operator's rights in a channel are checked when it is connected and on "Check rights", not before every send. If an operator loses admin rights in a channel, their queued posts still go out until the next check.
- Compose does not back up PostgreSQL.

## Documentation

- [Architecture and delivery semantics](docs/ARCHITECTURE.md)
- [Restoration notes: the 2025 prototype and what changed](docs/RESTORATION.md)
- [Security policy and deployment checklist](SECURITY.md)

## License

No license has been chosen yet, so all rights are reserved by the author.
