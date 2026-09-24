# Architecture

AsleFlow is one Python process with two jobs:

- an aiogram dispatcher that serves the operators' Telegram chats (dialogs, screens, buttons);
- a publisher loop that sends scheduled posts to Telegram channels.

PostgreSQL holds all durable state. Redis holds only unfinished dialogs (aiogram FSM), so a restart in the middle of a dialog does not lose it.

```mermaid
flowchart LR
    op([Operator]) -- messages, buttons --> dp
    subgraph process [AsleFlow process]
        dp[Dispatcher<br/>logging · access · DB session · user · i18n]
        svc[Services<br/>posts · channels · AI client]
        pub[Publisher loop]
    end
    dp --> svc
    svc --> pg[(PostgreSQL)]
    dp <--> redis[(Redis<br/>dialog state)]
    svc -- chat completions --> llm[OpenAI-compatible API]
    pub -- claim / finalize --> pg
    pub -- sendMessage --> tg[Telegram Bot API]
    pub -- result notices --> op
```

## Code map

- `main.py`: startup. Checks the database and its migration revision, connects Redis, starts polling and the publisher, and stops both cleanly.
- `bot/app.py`: wiring (dispatcher, middlewares, publisher). Tests use it too.
- `bot/config.py`: typed settings, validated at startup.
- `bot/middlewares/`: per-update pipeline. Order: logging, access (allowlist), DB session, user, i18n.
- `bot/handlers/`: thin Telegram handlers. `menu.py` is checked first, so menu buttons work in any dialog state.
- `bot/services/crud/`: data access. Every function takes the operator's id and only sees that operator's data.
- `bot/services/publishing/`: the publisher (`publisher.py`), error classification (`delivery.py`) and the loop (`runner.py`).
- `bot/services/channels.py`: checks channel rights with Telegram.
- `bot/services/ai/`: the client for the OpenAI-compatible Chat Completions API.
- `alembic/versions/`: the schema. The database is only ever created by migrations.

## Data model

- `users`: operators (Telegram id, name, language, time zone).
- `social_accounts`: connected channels (Telegram chat id, title, whether the bot can still post).
- `posts`: text, status, scheduled time, retry state, claim token, Telegram message id.
- `publication_attempts`: one row per send attempt. It is written before the request goes out and closed with its outcome.

## Post lifecycle

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> scheduled: schedule
    scheduled --> draft: unschedule
    scheduled --> publishing: claimed
    publishing --> published: Telegram confirmed
    publishing --> scheduled: certainly not sent, retry later
    publishing --> failed: rejected, or retries exhausted
    publishing --> unknown: answer lost, or claim expired
    unknown --> published: operator saw it in the channel
    unknown --> scheduled: operator: not there, send again
    unknown --> draft: operator
    failed --> scheduled: schedule again
    failed --> draft
```

## Delivery semantics

**Guarantee.** A post is sent automatically **at most once per scheduling round**. A second copy can appear only after a person looks at an `unknown` post and chooses "publish again".

**What is not claimed.** Exactly-once delivery. Telegram's `sendMessage` has no idempotency key, and the Bot API cannot read a channel's history. So when an answer is lost, the bot has no way to check whether the message exists.

### The publish cycle (`Publisher.run_cycle`)

1. **Expire stale claims.** A post that has been in `publishing` longer than the lease (`PUBLISH_CLAIM_LEASE_SECONDS`) belonged to a process that died mid-send. It moves to `unknown`, and its open attempt row is closed with `claim_expired`.

   Due posts that may no longer be sent become `failed` without a request. That happens when their channel is marked invalid (a rights check failed, or Telegram answered 403) or when their owner was removed from `ALLOWED_USER_IDS`.
2. **Claim one due post.** `SELECT … FOR UPDATE SKIP LOCKED` picks it and sets `status = publishing`, a new random `claim_token`, `claimed_at` and `attempts + 1`. An attempt row is inserted in the same transaction, which commits before any network call. Concurrent publishers (another task, a second replica) skip locked rows and never get the same post.
3. **Send it.** The text goes out as plain text (`parse_mode=None`) with a request timeout.
4. **Finalize.** A new transaction locks the post and checks that it is still `publishing` with the same `claim_token`. Only then does it apply the outcome.

   If the token no longer matches, the claim expired and someone else has decided since. The result is recorded on the attempt row but does not change the post.

   A late *success* is the exception, because the message now certainly exists:
   - If no newer attempt has started and the post is waiting (`unknown`, or queued again by the operator), it becomes `published`. This also cancels a retry that would now be a known duplicate.
   - Otherwise the post is left alone, and the operator is warned that the channel may have two copies.

   "Newer attempt" compares attempt row ids, which only grow. The `attempts` counter is reset by rescheduling, so it cannot be used for this.

Locks are always taken in the same order, post row first and then attempt rows, so the publisher and lease expiry cannot deadlock each other.

Steps 2–4 repeat up to `PUBLISH_BATCH_SIZE` times. Posts are claimed one at a time. If a whole batch were claimed up front, the last posts could outlive their lease while still waiting their turn.

### What each failure means

Classification lives in `bot/services/publishing/delivery.py`.

| Telegram / network result | Sent? | Outcome |
|---|---|---|
| success | yes | `published` |
| 429 flood control | no | retry after `retry_after` |
| TCP/TLS connect failed | no | retry with backoff |
| 401 token rejected | no | retry with backoff |
| other 4xx | no | `failed` |
| 403, "chat not found" | no | `failed`, channel marked invalid |
| 5xx | maybe | `unknown` |
| timeout, dropped connection | maybe | `unknown` |
| unreadable response | maybe | `unknown` |
| unexpected exception | maybe | `unknown` |

Retries back off exponentially (`PUBLISH_RETRY_BASE_SECONDS`, capped by `PUBLISH_RETRY_MAX_SECONDS`) and never wait less than Telegram's `retry_after`. After `PUBLISH_MAX_ATTEMPTS` the post is `failed`, and nothing has been sent.

### Failure scenarios (each one is a test in `tests/test_publisher.py`)

- **Two or more publishers race.** Four publishers over 30 due posts send 30 messages. If the row lock is removed, the same test sends 51 messages for 30 posts (measured 2026-12-13).
- **The answer is lost after Telegram created the message.** The fake API records the message, then answers after the client timeout. The post becomes `unknown`, and later cycles do not send it again.
- **The process dies after claiming.** The post stays `publishing` until the lease expires, then becomes `unknown`. It is not sent.
- **A slow send finishes after its claim expired.** If nothing newer happened, the post becomes `published`. If the operator has re-queued it and another publisher holds a new claim, the late result is ignored (fencing).
- **Flood control.** The post is retried no earlier than `retry_after`, and exactly one message goes out.
- **The first send worked after all.** The operator re-queued the post after a lost answer, and then the first send's confirmation arrives. The retry is cancelled and one message goes out. If a newer attempt had already started, the post is left to the operator, with a warning.
- **The operator deletes a post or a channel while it is being claimed.** The delete waits for the claim's row lock, then sees `publishing` and refuses. It never removes a row the publisher is about to send.
- **The channel was marked invalid after the post was scheduled.** The post fails and nothing is sent.

### Shutdown

On SIGTERM the publisher checks the stop flag before claiming each post, so it waits for at most one in-flight send, which completes and is recorded. It is cancelled only after a grace period (the Telegram request timeout plus 15 s; Compose allows 60 s). A send cut off that way is caught by the lease-expiry rule.

The publisher has its own small connection pool, so busy chats cannot leave it without a connection between a send and the write that records the result. It touches a heartbeat file after every post and every cycle, and the container healthcheck reads that file.

## Other decisions

- **Private by default.** `ALLOWED_USER_IDS` is required and may not be empty. Other users get a one-line refusal, and nothing about them is stored. The bot answers only in private chats; in a group, an operator's `/posts` would show their posts to everyone there.
- **Ownership in every query.** Callback data carries raw ids, so every post and channel function filters by the operator's id. State changes are single conditional `UPDATE … WHERE status IN (…)` statements, and a post delete is a conditional `DELETE`, so neither can interleave with a claim.
- **What the operator was told is what is stored.** Each update runs in one transaction. A handler can fail after its change, when it shows the result (an edit, a toast). If that failure comes from the Telegram API, the change is still committed. Rolling it back would undo something the operator had already seen confirmed; an "unscheduled" post would still be published.
- **Channel rights come from Telegram, not from the client.** Channels are picked with Telegram's `request_chat` button, which lists only channels where the operator can post. The bot then calls `getChatMember` for itself and for the operator. A channel is saved only if the bot can post there and the operator is the owner, or an admin who can post.

  "Check rights" repeats this later, and a 403 while publishing marks the channel invalid. A check that Telegram did not answer (timeout, flood control) proves nothing and changes nothing. Posts cannot be scheduled for an invalid channel. Ones already queued fail unsent, and only a successful rights check makes the channel valid again.

  The channel's name in the bot is the Telegram title at connection time, and after that only the operator's rename changes it.
- **Escaping by default.** Bot screens use HTML. The translator escapes every value substituted into a message unless it is explicitly marked as trusted markup.
- **Schema owned by migrations.** Tests build their database with `alembic upgrade head`. `alembic check` fails on any drift between models and migrations. The bot refuses to start against a database that is not at the migration head.
- **AI is optional and honest.** Without `OPENAI_API_KEY` the bot says AI drafting is off. The 2025 prototype returned canned template text instead. AI drafts are shown for review and stored only when the operator saves them. The prompt forbids invented facts and markup.
