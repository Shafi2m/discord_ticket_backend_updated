import asyncio
import json
import os

import discord
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from database import db
from bot import bot, notify_ticket_status, thread_queues, TicketActionView
from models.tickets_models import TicketForm

tickets_router = APIRouter()



@tickets_router.post("/send-ticket")
async def send_ticket(ticket_data: TicketForm):

    """Create a Discord ticket using Description and Category."""

    if not bot.is_ready():
        raise HTTPException(status_code=503, detail="Bot not ready")

    raw_channel_id = os.getenv("TICKETS_CHANNEL_ID")

    try:
        channel_id = int(raw_channel_id)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=500,
            detail="Invalid or missing TICKETS_CHANNEL_ID"
        )

    channel = bot.get_channel(channel_id)

    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            raise HTTPException(
                status_code=500,
                detail="Ticket channel not found or bot cannot access it"
            )

    if not isinstance(channel, discord.TextChannel):
        raise HTTPException(
            status_code=500,
            detail="TICKETS_CHANNEL_ID must be a text channel"
        )

    try:
        print("Creating ticket...")

        # Build initial embed
        embed = discord.Embed(
            title="New Support Ticket",
            description=ticket_data.description,
            color=discord.Color.blue(),
            timestamp=discord.utils.utcnow()
        )

        embed.add_field(
            name="Category",
            value=ticket_data.category,
            inline=True
        )

        embed.add_field(
            name="Status",
            value="Open",
            inline=True
        )

        embed.set_footer(text="Support Ticket System")

        # Send message to ticket channel
        message = await channel.send(embed=embed)

        # Create Discord thread
        thread = await message.create_thread(
            name=f"Ticket - {ticket_data.category}"[:100],
            auto_archive_duration=10080
        )

        # Generate ticket number
        ticket_number = str(thread.id)

        # Update embed with ticket number
        embed.title = f"Ticket #{ticket_number}"

        embed.add_field(
            name="Ticket Number",
            value=f"#{ticket_number}",
            inline=True
        )

        # Add ticket controls
        view = TicketActionView(
            thread_id=thread.id,
            timeout=None
        )

        await message.edit(embed=embed, view=view)

        # Send ticket details inside thread
        await thread.send(
            embed=embed,
            view=TicketActionView(
                thread_id=thread.id,
                timeout=None
            )
        )

        # Save ticket to MongoDB
        db.tickets.insert_one({
            "ticket_id": thread.id,
            "ticket_number": ticket_number,
            "description": ticket_data.description,
            "category": ticket_data.category,
            "status": "open",
            "created_at": discord.utils.utcnow()
        })

        print(f"Ticket #{ticket_number} created successfully")

    except Exception as exc:
        print(f"Ticket creation error: {type(exc).__name__}: {exc}")

        raise HTTPException(
            status_code=500,
            detail=f"{type(exc).__name__}: {exc}"
        )

    return {
        "ok": True,
        "thread_id": ticket_number,
        "ticket_number": ticket_number,
        "category": ticket_data.category,
        "description": ticket_data.description,
        "status": "open"
    }


@tickets_router.post("/{thread_id}/close")
async def close_ticket(thread_id: int):
    ticket = db.tickets.find_one({"ticket_id": thread_id})
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")

    await notify_ticket_status(thread_id, "closed")
    db.tickets.update_one({"ticket_id": thread_id}, {"$set": {"status": "closed"}})
    return {"ok": True, "thread_id": str(thread_id), "status": "closed"}


@tickets_router.get("/{thread_id}/stream")
async def stream_ticket_messages(thread_id: str):
    try:
        tid = int(thread_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid thread_id")

    ticket = db.tickets.find_one({"ticket_id": tid})
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket thread not found")

    queue: asyncio.Queue = asyncio.Queue()
    thread_queues[tid].append(queue)

    async def event_generator():
        try:
            while True:
                msg = await queue.get()
                yield f"data: {json.dumps(msg)}\\n\\n"
        except asyncio.CancelledError:
            raise
        finally:
            if queue in thread_queues[tid]:
                thread_queues[tid].remove(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@tickets_router.get("/debug/threads")
async def debug_threads():
    active_tickets = db.tickets.find({"status": {"$ne": "closed"}}, {"ticket_id": 1})
    return {
        "pid": os.getpid(),
        "bot_ready": bot.is_ready(),
        "ticket_threads": [str(doc["ticket_id"]) for doc in active_tickets],
    }
