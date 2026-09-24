# Security

## Reporting a vulnerability

Please use GitHub's **private vulnerability reporting** for this repository ("Security" tab → "Report a vulnerability"). Do not open a public issue for security problems.

## Deployment checklist

- Keep `.env` out of git. It holds `BOT_TOKEN`, the database and Redis passwords and the optional `OPENAI_API_KEY`. Generate passwords with `openssl rand -hex 24`.
- Set `ALLOWED_USER_IDS` to the operators' Telegram ids only. Anyone on the list can publish to every channel they connect and can spend the LLM budget.
- Do not publish the PostgreSQL or Redis ports. `compose.yaml` keeps them on the internal network on purpose.
- Give the bot only the channel right it needs: **Post messages**.
- If a token or password leaks, revoke it first, then clean up. Revoke the bot token with @BotFather (`/revoke`), and rotate the database password with `ALTER ROLE … PASSWORD`.
- Back up the PostgreSQL volume. The compose file does not do this for you.

## What the bot stores

- Operator Telegram ids, names and usernames.
- Connected channel ids and titles.
- Post texts and their publication history.

Logs record update ids, sender ids and timings, never message text.
