# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**TeleShare** is a Telegram automation system that combines a bot and userbot (human account client) for automatic message redirection and scheduled messaging. Written in Python 3, deployed on Heroku with a PostgreSQL backend.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run locally (requires .env file)
python main.py
```

Required `.env` variables:
```
API_ID=<Telegram app ID>
API_HASH=<Telegram app hash>
BOT_TOKEN=<BotFather token>
DATABASE_URL=postgres://user:pass@host:5432/dbname
PAINEL_SENHA=<panel password, 10+ chars>
```

## Architecture

### Dual-Client Model
- **Bot client**: Receives admin commands via `BOT_TOKEN`, drives menus and wizards in `handlers/commands.py`
- **User clients**: Multiple Telethon `StringSession` userbots that actually forward messages, managed in `teleshare.py`
- Both clients are started concurrently in `main.py` using asyncio tasks

### Core Data Flow
1. `main.py` boots the bot client and instantiates `TeleShare`, which loads userbot sessions from PostgreSQL and connects them
2. User clients listen for new messages (`handlers/messages.py`) and apply the redirection rules
3. Before forwarding, messages are filtered (`utils/filters.py`) and transformed (`utils/transformations.py`)
4. A background loop in `teleshare.py` handles scheduled messages and the link backup/swap system

### Dual-Storage Layer
- **Local**: `data/redirections.json` and `data/users.json` are the live working state
- **Cloud**: PostgreSQL holds session strings, scheduled messages, redirection backups, and bot settings
- `session_storage.py` (501 lines) owns all DB interaction; a 5-minute periodic backup syncs local JSON to the DB

### Key Files
| File | Role |
|------|------|
| `main.py` | Entry point; starts asyncio tasks for bot, forwarding loop, resource monitor, periodic backup |
| `teleshare.py` | `TeleShare` class — connects/manages userbot clients, link verification ("Bala na Agulha"), scheduling loop |
| `handlers/commands.py` | All bot command handlers and multi-step wizard menus (~2 272 lines) |
| `handlers/messages.py` | Message forwarding — album grouping, entity preservation, media re-upload |
| `session_storage.py` | PostgreSQL CRUD for sessions, schedules, redirections, settings |
| `utils/storage.py` | JSON read/write helpers for local state |
| `utils/filters.py` | Filter messages by type and keyword whitelists/blacklists |
| `utils/transformations.py` | Text/regex replacements, image watermarking |
| `config.py` | Loads env vars via python-dotenv |

### Panel (`painel/`)
Runs inside the bot process (aiohttp), started from `main.py`. `banco.py` holds tables and the copy/publication draw, `motor.py` the posting loop, `links.py` link checks and the clickli API client, `servidor.py` the HTTP API, `web/` the UI. A slot is reserved in `painel_posts` (unique) before sending, so it never posts twice. Only errors listed in `links.MORTE` count as a dead link.

## Important Patterns

### UTF-16 Entity Offsets
Telegram message entities use UTF-16 byte offsets. The `len_utf16()` helper in `utils/transformations.py` must be used whenever computing offsets after text mutations (e.g., regex substitution). Surrogates from emojis/custom emojis are counted as 2 code units. Getting this wrong silently corrupts formatting.

### Entity Serialization
`MessageEntity` objects are serialized to/from JSON for PostgreSQL storage (`serialize_entities` / `deserialize_entities` in `teleshare.py`). When adding new Telethon entity types, update both functions.

### Album (Grouped Media) Handling
Incoming grouped media arrives as separate events sharing an `album_id`. `handlers/messages.py` collects them in `albums_pending` with a short delay before forwarding as a group. Any logic touching individual messages must account for this buffering.

### Link Backup System ("Bala na Agulha")
Each redirection can have a primary link and backup links. The system periodically calls `ResolveUsernameRequest` (public) or `CheckChatInviteRequest` (private invite links) to verify liveness. When a link dies, it is swapped with a backup and all scheduled messages are updated in bulk.

### Scheduled Messages
- `once`: Single future send
- `daily`: Recurring, timezone is UTC-3 (São Mateus do Sul, Brazil) hardcoded in `teleshare.py`
- Stored in `scheduled_messages` PostgreSQL table; state is checked every loop iteration

### 2FA Login Flow
When connecting a userbot, the bot guides the user through phone → code → optional password. Codes prefixed with `aa` are treated as 2FA passwords (e.g., `aa123456` → password `123456`). See `handlers/commands.py` connect wizard.

## Deployment

Heroku `Procfile`:
```
web: chmod -R 777 ./data && python main.py
```

PostgreSQL tables are created automatically on first run. SSL is required for the DB connection (`sslmode=require` in `session_storage.py`).
