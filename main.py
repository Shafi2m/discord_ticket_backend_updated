"""FastAPI application and Discord bot lifecycle."""

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from bot import bot, log_bot_crash
from config import DISCORD_BOT_TOKEN, FRONTEND_ORIGINS
from database import ping_database
from routes.tickets_routes import tickets_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not DISCORD_BOT_TOKEN:
        raise RuntimeError("DISCORD_BOT_TOKEN is missing from your .env file")

    await ping_database()
    bot_task = asyncio.create_task(bot.start(DISCORD_BOT_TOKEN))
    bot_task.add_done_callback(log_bot_crash)

    try:
        yield
    finally:
        if not bot.is_closed():
            await bot.close()
        if not bot_task.done():
            bot_task.cancel()
            with suppress(asyncio.CancelledError):
                await bot_task


app = FastAPI(
    title="Discord Ticket API",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(tickets_router, prefix="/tickets", tags=["tickets"])


@app.get("/")
async def health_check():
    return {
        "ok": True,
        "bot_ready": bot.is_ready(),
        "websocket_path": "/tickets/{thread_id}/ws",
    }
