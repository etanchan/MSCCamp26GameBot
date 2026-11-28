# 🏛️ Build the Biggest Church — MYLC 2026 Telegram Bot

A Telegram-based church-building game for MYLC 2026. Groups compete to grow their church population through strategic decisions made via Telegram commands. A FastAPI backend serves the admin API and keeps the bot alive.

---

## 📋 Prerequisites

| Requirement | Minimum Version |
|---|---|
| Python | 3.11+ |
| pip | Latest |
| Docker + Docker Compose | v24+ (Docker route only) |

You will also need a **Telegram Bot Token** from [@BotFather](https://t.me/BotFather).

---

## ⚙️ Environment Setup

Regardless of which deployment method you choose, you must configure your environment variables first.

**1. Copy the example file:**
```bash
cp .env.example .env
```

**2. Edit `.env` and fill in your values:**
```env
# Your bot token from @BotFather
TELEGRAM_BOT_TOKEN=your_bot_token_here
# Optional HTTPS URL to the /scanner Mini App (e.g. via Cloudflare Tunnel)
# WEBAPP_URL=https://your-tunnel-domain.com/scanner
WEBAPP_URL=
# Optional bot username without @ for external camera deep links
# BOT_USERNAME=YourBotUsername

# Password leaders use to authenticate themselves
LEADER_PASSWORD=change-me

# Database URL (SQLite is the default — no extra setup needed)
DATABASE_URL=sqlite+aiosqlite:///./church_game.db

# FastAPI server settings
API_HOST=0.0.0.0
API_PORT=8000
SECRET_KEY=change-me-in-production

# Starting population for each church group
STARTING_POPULATION=10

# Cloudflare Tunnel (used by the cloudflared service in docker-compose.yml)
CLOUDFLARE_TUNNEL_TOKEN=
```

> **⚠️ Never commit your `.env` file to Git.** It is already listed in `.gitignore`.

---

## 🚀 Option A — Running with Uvicorn (Local / Dev)

This method runs the bot directly on your machine using a Python virtual environment.

### 1. Create and activate a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate      # macOS / Linux
# .venv\Scripts\activate       # Windows
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Start the server

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

For development with **auto-reload** on file changes:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

The API will be available at `http://localhost:8000`.  
Interactive API docs: `http://localhost:8000/docs`

The Telegram bot and database seeding both start automatically alongside the FastAPI server.

---

## 🐳 Option B — Running with Docker

This method containerises the entire application for a consistent, portable deployment. Recommended for production or running on a NAS (e.g. Synology).

### 1. Build and start the container

```bash
docker compose up -d --build
```

This will:
- Build the image from the `Dockerfile`
- Load your secrets from `.env`
- Create a named Docker volume (`mylc_data`) to persist the SQLite database across restarts
- Start the container in the background
- **Automatically seed** stations, levels, prerequisites, and groups on first boot

### 2. Check that it's running

```bash
docker compose ps
docker compose logs -f
```

The container has a health check built in — it will show as `healthy` once the API is responding.

### 3. Stop the bot

```bash
docker compose down
```

> **Note:** Your database is stored in the `mylc_data` Docker volume and is **not** deleted when you run `docker compose down`. To also remove the volume, add `--volumes`.

### Updating to a new version

```bash
git pull
docker compose up -d --build
```

Docker will rebuild only the layers that changed, then restart the container. On startup, any new station data (new hints, multipliers, etc.) defined in `scripts/seed.py` is automatically applied — **game progress is never touched**.

---

## 📁 Project Structure

```
.
├── app/
│   ├── main.py          # FastAPI entrypoint; serves /scanner + launches bot polling
│   ├── bot_runner.py    # Aiogram bot + dispatcher factory
│   ├── config.py        # Environment variable parsing
│   ├── config/
│   │   ├── church_upgrade_quizzes.json
│   │   └── corruption_quiz.json
│   ├── database.py      # SQLAlchemy async engine + session factory
│   ├── models.py        # ORM models (Group, Station, StationLevel, …)
│   ├── static/
│   │   └── scanner.html # Telegram Mini App native QR scanner page (/scanner)
│   ├── bot/             # Aiogram handlers, keyboards, and helpers
│   ├── routers/
│   │   └── admin.py     # FastAPI admin REST endpoints
│   └── services/        # Business logic & deterministic QR token services
├── assets/
│   └── guides/          # HTML help guides served via /help, /bothelp, /gamehelp
├── scripts/
│   ├── generate_qr_cards.py # Generates printable A4 station QR cards + fallback codes
│   ├── init_state.py    # Interactive CLI to set initial group populations & state
│   ├── seed.py          # Station/level/group definitions — auto-applied on startup
│   └── reseed.sh        # Dev helper: wipe DB and reseed via the admin API
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

---

## 📱 QR Station Scanning & Cloudflare Tunnel

Leaders mark stations complete by tapping **📷 Complete Station** on the reply keyboard, which opens Telegram's built-in QR scanner (`GET /scanner`) via a Telegram Mini App.

1. Put your `CLOUDFLARE_TUNNEL_TOKEN` and `WEBAPP_URL` (`https://your-tunnel-domain.com/scanner`) and `BOT_USERNAME` into `.env`. `docker-compose.yml` already includes a `cloudflared` container wired to `CLOUDFLARE_TUNNEL_TOKEN`.
2. In Cloudflare Zero Trust, point your tunnel's Public Hostname to `http://mylc-bot:8000` (optionally restrict the path to `/scanner`).
3. All mutating `/admin/*` endpoints require the `X-Admin-Key: <SECRET_KEY>` header.

### 🖨️ Printable QR Cards & Fallback Codes

Generate printable A4 QR cards (27 total: 9 stations × 3 levels, including the 3 Church Upgrade quiz cards) and 6-character fallback codes:

```bash
python3 scripts/generate_qr_cards.py
# or inside the running Docker container:
docker compose exec mylc-bot python scripts/generate_qr_cards.py
```

Tokens and fallback codes are derived deterministically from `SECRET_KEY` + station name + level number, so printed cards remain valid across database resets/reseeds as long as `SECRET_KEY` stays the same.

### 🏛️ Editing Church Upgrade Quizzes

The 3 Church Upgrade quizzes (Level 1, Level 2, Level 3) are loaded from `app/config/church_upgrade_quizzes.json`. Replace the placeholder questions with your own before starting the camp (`+5%` population per correct answer, `-2%` per wrong answer or 30s timeout; finishing the quiz upgrades the church tier).

---

## 🛠️ Admin API

Once running, the admin REST API is available at `http://localhost:8000`.

| Endpoint | Method | Auth | Description |
|---|---|---|---|
| `GET /` | `GET` | — | Health check |
| `GET /scanner` | `GET` | — | Telegram Mini App QR scanner page |
| `GET /docs` | `GET` | — | Interactive Swagger UI |
| `GET /admin/leaderboard` | `GET` | — | Live leaderboard |
| `GET /admin/stations` | `GET` | — | List all stations and levels |
| `GET /admin/groups` | `GET` | — | List all groups (with populations and church levels) |
| `POST /admin/groups` | `POST` | `X-Admin-Key` | Create a group |
| `PATCH /admin/groups/{id}` | `PATCH` | `X-Admin-Key` | Update a group's population, church level, or name |
| `POST /admin/groups/{id}/upgrade` | `POST` | `X-Admin-Key` | Manually apply an upgrade (admin override) |
| `POST /admin/stations` | `POST` | `X-Admin-Key` | Create a station |
| `POST /admin/stations/{id}/levels` | `POST` | `X-Admin-Key` | Add a level to a station |
| `POST /admin/initial-state` | `POST` | `X-Admin-Key` | Batch-set initial group state and optionally reset progress |
| `POST /admin/reseed` | `POST` | `X-Admin-Key` | Wipe DB and reseed from scratch (dev reset) |

---

## 🎛️ Setting Initial Game State

While the container is up, use the interactive CLI script to manually configure starting populations (e.g., from pre-game results), adjust church levels or group names, or reset game progress without wiping registered Telegram chats.

**Run from the host (reads `SECRET_KEY` and `API_PORT` from `.env` automatically):**
```bash
python3 scripts/init_state.py
# or against a remote host/port:
python3 scripts/init_state.py --host 192.168.1.100 --port 8000
```

**Or run inside the running container:**
```bash
docker compose exec mylc-bot python scripts/init_state.py
```

The CLI displays a live table of all groups and lets you:
1. Enter initial populations group-by-group (`Group 1` through `Group 12`, pressing Enter to keep existing values)
2. Edit a single group's population, church level, or name
3. Set the same population across all groups
4. Clear station completions, hints, and quiz progress while keeping groups and Telegram chats
5. Run a full destructive wipe and reseed

---

## 🔄 Resetting Game State (Dev)

To wipe all game progress and start fresh without exec-ing into the container:

```bash
bash scripts/reseed.sh
# or against a remote host:
bash scripts/reseed.sh 192.168.1.100 8000
```

The script reads `SECRET_KEY` from your `.env` automatically and calls `POST /admin/reseed`.

> **⚠️ This is destructive.** All group progress, populations, and chat states are permanently deleted. Station definitions are reloaded from `seed.py`.

---

## 🐛 Troubleshooting

**Bot doesn't respond after startup**  
→ Double-check that `TELEGRAM_BOT_TOKEN` in your `.env` is correct and the bot has been started in Telegram.

**Port 8000 is already in use**  
→ Change `API_PORT` in `.env` and update the port mapping in `docker-compose.yml` accordingly.

**Database errors on Docker**  
→ The container uses `/data/church_game.db` (mapped to the `mylc_data` volume). Ensure `DATABASE_URL` in the Docker environment override in `docker-compose.yml` is not overwritten in your `.env`.

**Permission errors on the database file (non-Docker)**  
→ Ensure the directory is writable by your current user.
