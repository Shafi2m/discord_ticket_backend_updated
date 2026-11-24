import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from bot import bot, discord_token, log_bot_crash
from routes.tickets_routes import tickets_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(bot.start(discord_token))
    task.add_done_callback(log_bot_crash)
    yield
    await bot.close()
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


app = FastAPI(lifespan=lifespan)

app.include_router(
    tickets_router,
    prefix="/tickets",
    tags=["tickets"],
)


@app.get("/")
async def get_test():
    return {"hello": "world", "bot_ready": bot.is_ready()}
