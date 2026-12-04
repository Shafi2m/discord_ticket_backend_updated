"""HTTP and WebSocket endpoints for support tickets."""

import asyncio
from datetime import datetime, timezone

import discord
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pymongo.errors import DuplicateKeyError

import base64
import binascii
from io import BytesIO

from bot import (
    TicketActionView,
    build_ticket_embed,
    bot,
    notify_ticket_message,
    notify_ticket_severity,
    notify_ticket_status,
)
from config import FRONTEND_ORIGINS, TICKETS_CHANNEL_ID
from database import (
    find_ticket,
    get_ticket_messages,
    insert_ticket,
    list_tickets,
    save_ticket_message,
    set_ticket_status,
    tickets,
)
import asyncio
from datetime import datetime, timezone
from io import BytesIO

import discord

from fastapi import (
    APIRouter,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
    Form,
    File,
    UploadFile,
)
from realtime import ConnectedClient, websocket_manager


tickets_router = APIRouter()


def parse_ticket_id(raw_ticket_id: str) -> int:
    try:
        return int(raw_ticket_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid ticket ID")

@tickets_router.get("/")
async def get_all_tickets():
    """Return all support tickets for the staff dashboard."""

    records = await list_tickets()

    result = []

    for ticket in records:
        raw_id = ticket.get("ticket_id", ticket.get("thread_id"))

        if raw_id is None:
            continue

        created_at = ticket.get("created_at")
        updated_at = ticket.get("updated_at")

        result.append({
            "ticket_id": str(raw_id),
            "thread_id": str(raw_id),
            "ticket_number": str(
                ticket.get("ticket_number") or raw_id
            ),
            "email": str(ticket.get("email") or ""),
            "category": str(ticket.get("category") or "Other"),
            "description": str(ticket.get("description") or ""),
            "status": str(ticket.get("status") or "open").lower(),
            "severity": str(ticket.get("severity") or "medium").lower(),
            "created_at": (
                created_at.isoformat()
                if hasattr(created_at, "isoformat")
                else str(created_at) if created_at else None
            ),
            "updated_at": (
                updated_at.isoformat()
                if hasattr(updated_at, "isoformat")
                else str(updated_at) if updated_at else None
            ),
        })

    # Most recently created tickets appear first.
    result.sort(
        key=lambda item: item["created_at"] or "",
        reverse=True
    )

    return {"tickets": result}




@tickets_router.post("/send-ticket", status_code=201)
async def send_ticket(
    email: str = Form(...),
    category: str = Form(...),
    description: str = Form(...),
    attachments: list[UploadFile] | None = File(default=None),
):
    MAX_FILE_SIZE = 5 * 1024 * 1024
    MAX_FILES = 5

    email = email.strip()
    category = category.strip()
    description = description.strip()

    if not email or not category or not description:
        raise HTTPException(
            status_code=400,
            detail="Email, category and description are required."
        )

    if len(description) > 4000:
        raise HTTPException(
            status_code=400,
            detail="Description is too long."
        )

    if not bot.is_ready():
        raise HTTPException(
            status_code=503,
            detail="Discord bot is not ready."
        )

    # Read and validate screenshots before creating the ticket.
    prepared_files = []

    for upload in attachments or []:

        if not upload.filename:
            continue

        filename = upload.filename.replace("\\", "/").split("/")[-1]

        extension = (
            "." + filename.rsplit(".", 1)[-1].lower()
            if "." in filename else ""
        )

        if extension not in {".jpg", ".jpeg", ".png"}:
            raise HTTPException(
                status_code=400,
                detail=f"{filename}: only JPG and PNG files are allowed."
            )

        content = await upload.read(MAX_FILE_SIZE + 1)
        await upload.close()

        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=400,
                detail=f"{filename}: file must be 5 MB or smaller."
            )

        if not content:
            raise HTTPException(
                status_code=400,
                detail=f"{filename}: file is empty."
            )

        prepared_files.append({
            "filename": filename,
            "content": content,
            "content_type": upload.content_type or "application/octet-stream",
        })

    if len(prepared_files) > MAX_FILES:
        raise HTTPException(
            status_code=400,
            detail="You can upload a maximum of 5 screenshots."
        )

    try:
        channel_id = int(TICKETS_CHANNEL_ID)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=500,
            detail="TICKETS_CHANNEL_ID is missing or invalid."
        )

    channel = bot.get_channel(channel_id)

    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.NotFound:
            raise HTTPException(
                status_code=404,
                detail="Ticket channel was not found."
            )
        except discord.Forbidden:
            raise HTTPException(
                status_code=403,
                detail="Bot cannot access the ticket channel."
            )
        except discord.HTTPException:
            raise HTTPException(
                status_code=502,
                detail="Could not contact the Discord ticket channel."
            )

    if not isinstance(channel, discord.TextChannel):
        raise HTTPException(
            status_code=400,
            detail="The configured ticket channel must be a text channel."
        )

    try:
        # Post a temporary panel first; Discord uses this message to create the thread.
        starter_message = await channel.send(
            embed=build_ticket_embed(
                ticket_id=None,
                email=email,
                category=category,
                description=description,
                status="open",
                guild=channel.guild,
            )
        )

        # Create the ticket conversation thread from the panel.
        thread = await starter_message.create_thread(
            name=f"🎫 {category}"[:100],
            auto_archive_duration=10080,
        )

        # Explicitly subscribe the bot to the new thread and ensure it is active.
        # This lets the bot post its panel and receive staff replies immediately.
        try:
            await thread.join()
            if thread.archived or thread.locked:
                await thread.edit(archived=False, locked=False)
            print(f"Bot joined and activated ticket thread #{thread.id}")
        except discord.Forbidden:
            # Thread creation normally subscribes its creator automatically;
            # log the permission issue but continue ticket setup.
            print(f"Could not explicitly join thread #{thread.id}; continuing.")
        except discord.HTTPException as exc:
            print(f"Could not activate thread #{thread.id}: {exc}")

        ticket_number = str(thread.id)
        guild_id = thread.guild.id

        # Build the final panel now that the ticket reference is known.
        embed = build_ticket_embed(
            ticket_id=thread.id,
            email=email,
            category=category,
            description=description,
            status="open",
            severity="medium",
            guild=thread.guild,
        )

        await starter_message.edit(
            embed=embed,
            view=TicketActionView(
                thread.id,
                "open",
                guild_id=guild_id,
                timeout=None,
            ),
        )

        thread_message = await thread.send(
            embed=embed,
            view=TicketActionView(
                thread.id,
                "open",
                guild_id=guild_id,
                timeout=None,
            ),
        )

        # Save the ticket in MongoDB.
        ticket_record = {
            "ticket_id": thread.id,
            "ticket_number": ticket_number,
            "email": email,
            "description": description,
            "category": category,
            "status": "open",
            "severity": "medium",
            "created_at": datetime.now(timezone.utc),
            "starter_message_id": starter_message.id,
            "thread_message_id": thread_message.id,
            "guild_id": guild_id,
        }

        await insert_ticket(ticket_record)

        uploaded_attachments = []

        # Upload screenshots into the Discord ticket thread.
        if prepared_files:

            discord_files = [
                discord.File(
                    BytesIO(item["content"]),
                    filename=item["filename"]
                )
                for item in prepared_files
            ]

            try:
                upload_message = await thread.send(
                    content=f"Screenshots submitted by {email}",
                    files=discord_files,
                    allowed_mentions=discord.AllowedMentions.none()
                )
            finally:
                for discord_file in discord_files:
                    discord_file.close()

            uploaded_attachments = [
                {
                    "filename": item.filename,
                    "url": item.url,
                    "content_type": item.content_type,
                    "size": item.size,
                }
                for item in upload_message.attachments
            ]

            # Save the attachments in the ticket conversation history.
            await save_ticket_message(
                thread.id,
                {
                    "message": "Screenshots attached to support request",
                    "author": email,
                    "author_id": "support-form",
                    "sender": "customer",
                    "timestamp_utc": upload_message.created_at.isoformat(),
                    "message_id": str(upload_message.id),
                    "attachments": uploaded_attachments,
                }
            )

            # Notify any browsers already connected to this ticket.
            await notify_ticket_message(
                thread.id,
                {
                    "message": "Screenshots attached to support request",
                    "author": email,
                    "author_id": "support-form",
                    "sender": "customer",
                    "timestamp_utc": upload_message.created_at.isoformat(),
                    "message_id": str(upload_message.id),
                    "attachments": uploaded_attachments,
                }
            )

        print(f"Created ticket #{ticket_number}")

        return {
            "ok": True,
            "thread_id": ticket_number,
            "ticket_number": ticket_number,
            "email": email,
            "category": category,
            "description": description,
            "status": "open",
            "attachments": uploaded_attachments,
        }

    except HTTPException:
        raise

    except discord.Forbidden:
        raise HTTPException(
            status_code=403,
            detail="The bot does not have permission to create tickets or upload files."
        )

    except discord.HTTPException as exc:
        print(f"Discord ticket error: {exc}")
        raise HTTPException(
            status_code=502,
            detail="Discord could not create the ticket or upload its screenshots."
        )

    except Exception as exc:
        print(f"Ticket creation failed: {type(exc).__name__}: {exc}")
        raise HTTPException(
            status_code=500,
            detail="Could not create the support ticket."
        )



@tickets_router.get("/{thread_id}/messages")
async def get_messages(thread_id: str):
    """Optional HTTP history endpoint; live updates use WebSockets."""
    ticket_id = parse_ticket_id(thread_id)
    ticket = await find_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")

    return {
        "ticket_id": str(ticket_id),
        "messages": await get_ticket_messages(ticket_id),
    }


@tickets_router.post("/{thread_id}/close")
async def close_ticket(thread_id: str):
    """Keep the original close-ticket API and notify connected WebSocket clients."""
    ticket_id = parse_ticket_id(thread_id)
    ticket = await find_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")

    await set_ticket_status(ticket_id, "closed")
    await notify_ticket_status(ticket_id, "closed")
    return {"ok": True, "thread_id": str(ticket_id), "status": "closed"}
@tickets_router.post("/{thread_id}/reopen")
async def reopen_ticket(thread_id: str):

    ticket_id = parse_ticket_id(thread_id)

    ticket = await find_ticket(ticket_id)

    if not ticket:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found"
        )

    if not bot.is_ready():
        raise HTTPException(
            status_code=503,
            detail="Discord bot is not ready"
        )

    thread = bot.get_channel(ticket_id)

    if thread is None:
        try:
            thread = await bot.fetch_channel(ticket_id)
        except discord.NotFound:
            raise HTTPException(
                status_code=404,
                detail="Discord thread not found"
            )
        except discord.Forbidden:
            raise HTTPException(
                status_code=403,
                detail="Bot cannot access this thread"
            )

    if not isinstance(thread, discord.Thread):
        raise HTTPException(
            status_code=400,
            detail="Ticket ID is not a Discord thread"
        )

    try:
        # Restore the conversation thread.
        await thread.edit(
            archived=False,
            locked=False
        )

        await thread.join()

        await set_ticket_status(ticket_id, "open")

        severity = ticket.get("severity", "medium")

        # Rebuild the ticket panel with its updated status.
        embed = build_ticket_embed(
            ticket_id=ticket_id,
            email=ticket.get("email", ""),
            category=ticket.get("category", "Other"),
            description=ticket.get("description", ""),
            status="open",
            severity=severity,
            guild=thread.guild,
            created_at=ticket.get("created_at")
        )

        view = TicketActionView(
            ticket_id,
            "open",
            guild_id=thread.guild.id,
            severity=severity,
            timeout=None
        )

        # Update the original ticket panel.
        if thread.parent_id:
            parent = bot.get_channel(thread.parent_id)

            if parent is None:
                parent = await bot.fetch_channel(thread.parent_id)

            if isinstance(parent, discord.TextChannel):
                starter_id = int(
                    ticket.get("starter_message_id") or ticket_id
                )

                starter = await parent.fetch_message(starter_id)

                await starter.edit(
                    embed=embed,
                    view=view
                )

        # Update the panel inside the conversation.
        panel_id = ticket.get("thread_message_id")

        if panel_id:
            panel = await thread.fetch_message(int(panel_id))

            await panel.edit(
                embed=embed,
                view=view
            )

        await notify_ticket_status(ticket_id, "open")

        await thread.send(
            "🔓 **This ticket has been re-opened by support.**",
            allowed_mentions=discord.AllowedMentions.none()
        )

        return {
            "ok": True,
            "ticket_id": str(ticket_id),
            "status": "open"
        }

    except discord.Forbidden:
        raise HTTPException(
            status_code=403,
            detail="Bot does not have permission to reopen this ticket"
        )

    except discord.HTTPException as exc:
        print(f"Ticket reopening error: {exc}")

        raise HTTPException(
            status_code=502,
            detail="Discord could not reopen the ticket"
        )



@tickets_router.websocket("/{thread_id}/ws")
async def ticket_websocket(websocket: WebSocket, thread_id: str):

    peer = None

    print("\n========== WEBSOCKET STARTED ==========")
    print("Ticket ID:", thread_id)
    print("Origin:", websocket.headers.get("origin"))

    # Accept first so we can return an actual diagnostic.
    await websocket.accept()

    try:
        origin = websocket.headers.get("origin")

        if origin and origin not in FRONTEND_ORIGINS:
            print("ERROR: Origin rejected:", origin)
            await websocket.send_json({
                "type": "error",
                "detail": f"Origin rejected: {origin}"
            })
            await websocket.close(code=4403)
            return

        try:
            ticket_id = int(thread_id)
        except ValueError:
            await websocket.send_json({
                "type": "error",
                "detail": "Invalid ticket ID"
            })
            await websocket.close(code=4400)
            return

        ticket = await find_ticket(ticket_id)

        if not ticket:
            print("ERROR: Ticket not found in MongoDB:", ticket_id)

            await websocket.send_json({
                "type": "error",
                "detail": "Ticket not found in MongoDB"
            })

            await websocket.close(code=4404)
            return

        print("SUCCESS: Ticket found in MongoDB")

        peer = await websocket_manager.connect(
            websocket,
            ticket_id,
            already_accepted=True
        )

        await peer.send_json({
            "type": "history",
            "thread_id": str(ticket_id),
            "messages": await get_ticket_messages(ticket_id)
        })

        print("SUCCESS: WebSocket fully connected!")

        while True:

            data = await websocket.receive_json()

            if not isinstance(data, dict):
                continue

            if data.get("type") != "message":
                continue

            text = str(data.get("message") or "").strip()
            attachment = data.get("attachment")

            if not text and not attachment:
                await peer.send_json({
                    "type": "error",
                    "detail": "Empty message"
                })
                continue

            if len(text) > 2000:
                await peer.send_json({
                    "type": "error",
                    "detail": "Message too long"
                })
                continue

print("Received website message:", text[:100])

# Check the ticket is still open.
latest_ticket = await find_ticket(ticket_id)

if not latest_ticket:
    await peer.send_json({
        "type": "error",
        "detail": "Ticket not found"
    })
    continue

if latest_ticket.get("status") in ("closed", "resolved"):
    await peer.send_json({
        "type": "error",
        "detail": "This ticket is closed"
    })
    continue

if not bot.is_ready():
    await peer.send_json({
        "type": "error",
        "detail": "Discord bot is not ready"
    })
    continue

# Find the Discord thread.
thread = bot.get_channel(ticket_id)

if thread is None:
    try:
        thread = await bot.fetch_channel(ticket_id)
    except discord.NotFound:
        await peer.send_json({
            "type": "error",
            "detail": "Discord thread not found"
        })
        continue
    except discord.Forbidden:
        await peer.send_json({
            "type": "error",
            "detail": "Bot cannot access this thread"
        })
        continue

if not isinstance(thread, discord.Thread):
    await peer.send_json({
        "type": "error",
        "detail": "Invalid Discord ticket thread"
    })
    continue

if thread.locked:
    await peer.send_json({
        "type": "error",
        "detail": "This ticket is locked"
    })
    continue

try:
    if thread.archived:
        await thread.edit(archived=False)

    attachment = data.get("attachment")
    discord_file = None

    # Process an optional attachment.
    if attachment:
        filename = str(attachment.get("filename", "file"))
        filename = filename.replace("\\", "/").split("/")[-1]

        file_data = attachment.get("data", "")

        file_bytes = base64.b64decode(
            file_data,
            validate=True
        )

        if not file_bytes or len(file_bytes) > 5 * 1024 * 1024:
            await peer.send_json({
                "type": "error",
                "detail": "Attachment must be between 1 byte and 5 MB"
            })
            continue

        allowed_extensions = {
            ".png", ".jpg", ".jpeg", ".gif", ".webp",
            ".pdf", ".txt", ".csv", ".docx", ".xlsx", ".pptx"
        }

        extension = (
            "." + filename.rsplit(".", 1)[-1].lower()
            if "." in filename else ""
        )

        if extension not in allowed_extensions:
            await peer.send_json({
                "type": "error",
                "detail": "Unsupported attachment type"
            })
            continue

        discord_file = discord.File(
            BytesIO(file_bytes),
            filename=filename
        )

    # Prepare the Discord message.
    if text:
        content = f"**Customer:** {text}"
    else:
        content = f"**Customer sent an attachment: {filename}**"

    send_options = {
        "content": content,
        "allowed_mentions": discord.AllowedMentions.none()
    }

    if discord_file:
        send_options["file"] = discord_file

    try:
        discord_message = await thread.send(**send_options)
    finally:
        if discord_file:
            discord_file.close()

    # Get uploaded attachment URLs.
    saved_attachments = [
        {
            "filename": item.filename,
            "url": item.url,
            "content_type": item.content_type,
            "size": item.size
        }
        for item in discord_message.attachments
    ]

    # Prepare the MongoDB message.
    message_record = {
        "client_id": data.get("client_id"),
        "message": text or f"Sent an attachment: {filename}",
        "author": "Customer",
        "author_id": "website",
        "sender": "customer",
        "timestamp_utc": discord_message.created_at.isoformat(),
        "message_id": str(discord_message.id),
        "attachments": saved_attachments
    }

    # Save the message.
    await save_ticket_message(
        ticket_id,
        message_record
    )

    # Send it to everyone viewing this ticket.
    await notify_ticket_message(
        ticket_id,
        message_record
    )

    print(
        f"SUCCESS: Website message sent to Discord ticket #{ticket_id}"
    )

except discord.Forbidden:
    await peer.send_json({
        "type": "error",
        "detail": "Bot does not have permission to send messages or upload files"
    })

except discord.HTTPException as exc:
    print("DISCORD ERROR:", repr(exc))

    await peer.send_json({
        "type": "error",
        "detail": "Discord failed to send the message"
    })

except (ValueError, binascii.Error) as exc:
    print("ATTACHMENT ERROR:", repr(exc))

    await peer.send_json({
        "type": "error",
        "detail": "Invalid attachment data"
    })

except Exception as exc:
    print("MESSAGE ERROR:", type(exc).__name__, repr(exc))

    await peer.send_json({
        "type": "error",
        "detail": "Could not send or save the message"
    })


    except WebSocketDisconnect:
        print("Website disconnected:", thread_id)

    except Exception as exc:
        print(
            "WEBSOCKET ERROR:",
            type(exc).__name__,
            str(exc)
        )

        try:
            await websocket.send_json({
                "type": "error",
                "detail": "Backend error: " + str(exc)
            })
            await websocket.close(code=1011)
        except Exception:
            pass

    finally:
        if peer is not None:
            await websocket_manager.disconnect(peer, int(thread_id))

@tickets_router.get("/debug/threads")
async def debug_threads():
    active_tickets = await asyncio.to_thread(
        lambda: list(tickets.find({"status": {"$ne": "closed"}}, {"ticket_id": 1}))
    )
    return {
        "bot_ready": bot.is_ready(),
        "ticket_threads": [str(doc["ticket_id"]) for doc in active_tickets],
    }
