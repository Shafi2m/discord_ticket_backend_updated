# Discord Ticket Backend

This project contains the FastAPI backend and Discord bot only. It does not include a website frontend.

## Ticket form API

`POST /tickets/send-ticket`

The request body now contains only two fields:

```json
{
  "description": "A detailed explanation of the issue.",
  "category": "Technical Support"
}
```

For compatibility, `Description` and `Category` (capitalized) are also accepted.

The backend creates a Discord thread. The Discord thread ID is the ticket number. The response includes:

```json
{
  "ok": true,
  "thread_id": "123456789012345678",
  "ticket_number": "123456789012345678",
  "category": "Technical Support",
  "description": "A detailed explanation of the issue.",
  "status": "open"
}
```

The Discord ticket embed and MongoDB record contain the description, category, ticket number, and status. The old Name, Problem, Severity, and Affected fields have been removed from the API model and ticket creation logic.

## Setup

1. Install Python dependencies: `pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill in the Discord bot token and ticket channel ID.
3. Ensure MongoDB is running at `mongodb://localhost:27017/` (the current `database.py` connection).
4. Enable the bot's Message Content Intent in the Discord Developer Portal if you use the ticket message stream.
5. Start the API with `uvicorn main:app --reload`.

Do not share your `.env` file or commit your bot token.
