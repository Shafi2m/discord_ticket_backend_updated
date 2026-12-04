# Discord Ticket Backend — WebSocket Version

This backend keeps the original ticket creation and Discord ticket controls, and replaces the old Server-Sent Events stream with a two-way WebSocket chat.

## Files

- `main.py` — FastAPI app and Discord bot lifecycle
- `config.py` — loads environment variables
- `database.py` — MongoDB collections, indexes, and data helpers
- `realtime.py` — WebSocket connection manager
- `bot.py` — Discord bot, persistent ticket controls, and staff-message forwarding
- `routes/tickets_routes.py` — ticket HTTP endpoints and WebSocket endpoint
- `models/tickets_models.py` — ticket form request model

## Install

Use Python 3.11 or newer (your Python 3.13 setup is supported).

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in the bot token and ticket channel ID. Do not commit `.env` or share the bot token.

Make sure MongoDB is running, then start the backend from this folder:

```bash
uvicorn main:app --reload
```

## Existing endpoints retained

- `POST /tickets/send-ticket` — creates a Discord ticket thread from `{ "description": "...", "category": "..." }`
- `POST /tickets/{thread_id}/close` — marks a ticket closed
- `GET /tickets/{thread_id}/messages` — retrieves chat history
- `GET /tickets/debug/threads` — lists active ticket IDs
- `GET /` — health check

## WebSocket

Connect the website to:

```text
ws://localhost:8000/tickets/TICKET_THREAD_ID/ws
```

The server sends an initial event:

```json
{"type":"history","messages":[]}
```

Send a customer message:

```json
{"type":"message","message":"Hello from the website"}
```

Incoming message event:

```json
{"type":"new_message","message":{"message":"Hello","sender":"staff"}}
```

Ticket status event:

```json
{"type":"status_change","status":"in_progress"}
```

## Discord setup

Enable **Message Content Intent** for the bot in the Discord Developer Portal. The bot needs permission to view the ticket channel, create threads, send messages, read message history, embed links, and manage threads (to archive/unarchive and lock/unlock them).

## Existing MongoDB data

The new layout stores one document per ticket in `dcbot.messages`, with a `messages` array. Older one-message-per-document records with a `thread_id` are still read by the history endpoint and WebSocket history response. The partial unique index deliberately excludes old records without a numeric `ticket_id`.

## Important deployment note

This is a local-development integration. The WebSocket URL currently identifies a ticket by its Discord thread ID and does not authenticate the customer. Before making the site public, add a secure per-ticket access token or customer login and validate it before accepting the WebSocket. Run one Uvicorn worker while using the in-memory WebSocket connection manager; multiple workers need shared pub/sub (for example Redis).


## Discord ticket panel UI refresh

The ticket panels now have a branded Support Desk embed, clear customer/category/status/reference fields, status colours, emoji-labelled status choices, an Open Conversation link, and a Close/Re-open button. Status changes refresh both the parent-channel panel and the panel inside the ticket thread. Existing status actions and persistent controls are retained.

The original `.env` was intentionally not included in the package. Keep your existing local `.env` file and do not upload or commit it.


## Severity dropdown and automatic thread join

- The Discord dropdown now sets severity (Low, Medium, High, Critical).
- Ticket status remains separate and is controlled by the Close/Re-open button.
- New tickets start at Medium severity. Existing tickets without a severity value display as Medium until changed.
- Severity is saved in MongoDB and broadcast to connected WebSocket clients as a `severity_change` event.
- When a thread is created, the bot explicitly joins it and ensures it is not archived or locked before posting the thread panel. This lets the bot participate and receive replies. Discord does not let a bot force the Discord desktop/mobile client window to open for every staff member; the Open Conversation link provides a direct shortcut.
