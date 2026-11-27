
import asyncio
import io
import json
import os

import discord
from fastapi import APIRouter, HTTPException, Form, File, UploadFile
from fastapi.responses import StreamingResponse

from database import db
from bot import (
    bot,
    notify_ticket_status,
    thread_queues,
    TicketActionView,
)

tickets_router = APIRouter()


@tickets_router.post("/send-ticket")
async def send_ticket(
    email: str = Form(...),
    category: str = Form(...),
    description: str = Form(...),
    attachments: list[UploadFile] = File(default=[]),
):
    """Create a Discord ticket from form fields and screenshot uploads."""

    email = email.strip()
    category = category.strip()
    description = description.strip()

    if not email:
        raise HTTPException(status_code=422, detail="Email is required")

    if not category:
        raise HTTPException(status_code=422, detail="Category is required")

    if not description or len(description) > 4000:
        raise HTTPException(
            status_code=422,
            detail="Description is required and must be 4000 characters or fewer",
        )

    allowed_extensions = {".png", ".jpg", ".jpeg"}
    max_file_size = 8 * 1024 * 1024

    prepared_files = []
    attachment_metadata = []

    try:
        for upload in attachments:
            if not upload or not upload.filename:
                continue

            extension = os.path.splitext(upload.filename)[1].lower()

            if extension not in allowed_extensions:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Unsupported attachment type: {upload.filename}. "
                        "Only PNG and JPG images are allowed."
                    ),
                )

            content = await upload.read()

            if len(content) > max_file_size:
                raise HTTPException(
                    status_code=413,
                    detail=f"{upload.filename} is larger than the 8 MB limit.",
                )

            is_png = content.startswith(b"\x89PNG\r\n\x1a\n")
            is_jpeg = content.startswith(b"\xff\xd8\xff")

            if not (is_png if extension == ".png" else is_jpeg):
                raise HTTPException(
                    status_code=400,
                    detail=f"{upload.filename} is not a valid PNG/JPG image.",
                )

            safe_filename = os.path.basename(upload.filename)

            prepared_files.append(
                discord.File(
                    fp=io.BytesIO(content),
                    filename=safe_filename,
                )
            )

            attachment_metadata.append({
                "filename": safe_filename,
                "content_type": upload.content_type,
                "size": len(content),
            })

        if not bot.is_ready():
            raise HTTPException(status_code=503, detail="Bot not ready")

        raw_channel_id = os.getenv("TICKETS_CHANNEL_ID")

        try:
            channel_id = int(raw_channel_id)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=500,
                detail="Invalid or missing TICKETS_CHANNEL_ID",
            )

        channel = bot.get_channel(channel_id)

        if channel is None:
            try:
                channel = await bot.fetch_channel(channel_id)
            except (
                discord.NotFound,
                discord.Forbidden,
                discord.HTTPException,
            ):
                raise HTTPException(
                    status_code=500,
                    detail="Ticket channel not found or bot cannot access it",
                )

        if not isinstance(channel, discord.TextChannel):
            raise HTTPException(
                status_code=500,
                detail="TICKETS_CHANNEL_ID must be a text channel",
            )

        print("Creating ticket...")

        embed = discord.Embed(
            title="New Support Ticket",
            description=description,
            color=discord.Color.blue(),
            timestamp=discord.utils.utcnow(),
        )

        embed.add_field(name="Email", value=email, inline=False)
        embed.add_field(name="Category", value=category, inline=True)
        embed.add_field(name="Status", value="Open", inline=True)
        embed.set_footer(text="Support Ticket System")

        message = await channel.send(embed=embed)

        thread = await message.create_thread(
            name=f"Ticket - {category}"[:100],
            auto_archive_duration=10080,
        )

        ticket_number = str(thread.id)

        embed.title = f"Ticket #{ticket_number}"

        embed.add_field(
            name="Ticket Number",
            value=f"#{ticket_number}",
            inline=True,
        )

        await message.edit(
            embed=embed,
            view=TicketActionView(thread_id=thread.id, timeout=None),
        )

        await thread.send(
            embed=embed,
            view=TicketActionView(thread_id=thread.id, timeout=None),
        )

        if prepared_files:
            await thread.send(
                content="Screenshots attached to this ticket:",
                files=prepared_files,
            )

        db.tickets.insert_one({
            "ticket_id": thread.id,
            "ticket_number": ticket_number,
            "email": email,
            "description": description,
            "category": category,
            "attachments": attachment_metadata,
            "status": "open",
            "created_at": discord.utils.utcnow(),
        })

        print(f"Ticket #{ticket_number} created successfully")

        return {
            "ok": True,
            "thread_id": ticket_number,
            "ticket_number": ticket_number,
            "email": email,
            "category": category,
            "description": description,
            "attachments": attachment_metadata,
            "status": "open",
        }

    except HTTPException:
        raise

    except Exception as exc:
        print(f"Ticket creation error: {type(exc).__name__}: {exc}")

        raise HTTPException(
            status_code=500,
            detail=f"{type(exc).__name__}: {exc}",
        )

    finally:
        for file in prepared_files:
            file.close()

        for upload in attachments:
            await upload.close()


@tickets_router.post("/{thread_id}/close")
async def close_ticket(thread_id: int):
    ticket = db.tickets.find_one({"ticket_id": thread_id})

    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")

    await notify_ticket_status(thread_id, "closed")

    db.tickets.update_one(
        {"ticket_id": thread_id},
        {"$set": {"status": "closed"}},
    )

    return {
        "ok": True,
        "thread_id": str(thread_id),
        "status": "closed",
    }


@tickets_router.get("/{thread_id}/stream")
async def stream_ticket_messages(thread_id: str):
    try:
        tid = int(thread_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid thread_id")

    ticket = db.tickets.find_one({"ticket_id": tid})

    if not ticket:
        raise HTTPException(
            status_code=404,
            detail="Ticket thread not found",
        )

    queue: asyncio.Queue = asyncio.Queue()
    thread_queues[tid].append(queue)

    async def event_generator():
        try:
            while True:
                msg = await queue.get()
                yield f"data: {json.dumps(msg)}\n\n"

        except asyncio.CancelledError:
            raise

        finally:
            if queue in thread_queues[tid]:
                thread_queues[tid].remove(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
    )


@tickets_router.get("/debug/threads")
async def debug_threads():
    active_tickets = db.tickets.find(
        {"status": {"$ne": "closed"}},
        {"ticket_id": 1},
    )

    return {
        "pid": os.getpid(),
        "bot_ready": bot.is_ready(),
        "ticket_threads": [
            str(doc["ticket_id"]) for doc in active_tickets
        ],
    }
