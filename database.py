"""MongoDB connection and ticket/message data helpers."""

import asyncio
from datetime import datetime, timezone
from typing import Any

from pymongo import ASCENDING, MongoClient

from config import MONGODB_DATABASE, MONGODB_URI

client = MongoClient(
    MONGODB_URI,
    serverSelectionTimeoutMS=5000,
)
db = client[MONGODB_DATABASE]
tickets = db["tickets"]
messages = db["messages"]

# A ticket has one record in tickets.
# Keep MongoDB's default index names (ticket_id_1 / thread_id_1) so these
# calls are compatible with indexes created by the previous backend version.
tickets.create_index(
    [("ticket_id", ASCENDING)],
    unique=True,
)

# Keep the old per-message index. It also creates the messages collection
# before we inspect its indexes below, and the new ticket documents retain
# a unique top-level message_id value for compatibility.
messages.create_index([("message_id", ASCENDING)], unique=True)

# A ticket has one message document. The partial filter deliberately excludes
# older per-message documents that do not contain a numeric ticket_id.
# Older versions may have created a unique ticket_id index with a different
# partial filter. Drop only that index (never any documents), then recreate it
# with the numeric filter so legacy null values cannot block startup.
expected_ticket_filter = {"ticket_id": {"$type": "number"}}
has_expected_ticket_index = False

for existing_index in messages.list_indexes():
    if existing_index.get("key") == {"ticket_id": 1}:
        is_expected = (
            existing_index.get("unique") is True
            and existing_index.get("partialFilterExpression") == expected_ticket_filter
        )
        if is_expected:
            has_expected_ticket_index = True
        else:
            # This is an old app index with incompatible options. Dropping an
            # index does not delete or alter any message documents.
            messages.drop_index(existing_index["name"])

if not has_expected_ticket_index:
    messages.create_index(
        [("ticket_id", ASCENDING)],
        unique=True,
        partialFilterExpression=expected_ticket_filter,
    )

# Keep this non-unique index to help read older per-message records.
messages.create_index([("thread_id", ASCENDING)])


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def find_ticket(ticket_id: int) -> dict[str, Any] | None:
    return await asyncio.to_thread(
        tickets.find_one,
        {"ticket_id": ticket_id},
    )


async def list_tickets() -> list[dict[str, Any]]:
    return await asyncio.to_thread(
        lambda: list(tickets.find({}))
    )


async def insert_ticket(ticket_record: dict[str, Any]) -> None:
    await asyncio.to_thread(tickets.insert_one, ticket_record)


async def set_ticket_status(ticket_id: int, status: str) -> bool:
    result = await asyncio.to_thread(
        tickets.update_one,
        {"ticket_id": ticket_id},
        {"$set": {"status": status, "updated_at": utc_now()}},
    )
    return result.matched_count > 0


async def set_ticket_severity(ticket_id: int, severity: str) -> bool:
    result = await asyncio.to_thread(
        tickets.update_one,
        {"ticket_id": ticket_id},
        {"$set": {"severity": severity, "updated_at": utc_now()}},
    )
    return result.matched_count > 0


async def save_ticket_message(
    ticket_id: int,
    message_record: dict[str, Any],
) -> None:
    """Append one message to the ticket's single MongoDB document."""
    await asyncio.to_thread(
        messages.update_one,
        {"ticket_id": ticket_id},
        {
            "$setOnInsert": {
                "ticket_id": ticket_id,
                "thread_id": ticket_id,
                # Retains compatibility with an older unique message_id index.
                "message_id": f"ticket:{ticket_id}",
                "created_at": utc_now(),
            },
            "$set": {"updated_at": utc_now()},
            "$push": {"messages": message_record},
        },
        upsert=True,
    )


def _normalise_legacy_message(document: dict[str, Any]) -> dict[str, Any] | None:
    """Convert older one-document-per-message records to the current shape."""
    text = (
        document.get("message")
        or document.get("content")
        or document.get("text")
        or ""
    )
    attachments = document.get("attachments") or []

    if not text and not attachments:
        return None

    timestamp = (
        document.get("timestamp_utc")
        or document.get("timestamp")
        or document.get("created_at")
    )
    if isinstance(timestamp, datetime):
        timestamp = timestamp.isoformat()
    elif not timestamp:
        timestamp = utc_now().isoformat()
    else:
        timestamp = str(timestamp)

    message_id = document.get("message_id") or f"legacy:{document.get('_id')}"

    return {
        "message": str(text) if text else "Sent an attachment",
        "author": str(document.get("author", "Staff")),
        "author_id": str(document.get("author_id", "")),
        "sender": str(document.get("sender", "staff")),
        "timestamp_utc": timestamp,
        "message_id": str(message_id),
        "attachments": attachments,
    }


async def get_ticket_messages(ticket_id: int) -> list[dict[str, Any]]:
    """Read new ticket-array messages and older legacy message documents."""
    current_document = await asyncio.to_thread(
        messages.find_one,
        {"ticket_id": ticket_id, "messages": {"$exists": True}},
        {"_id": 0, "messages": 1},
    )
    current_messages = (
        current_document.get("messages", []) if current_document else []
    )

    legacy_documents = await asyncio.to_thread(
        lambda: list(
            messages.find(
                {
                    "$or": [
                        {"thread_id": {"$in": [ticket_id, str(ticket_id)]}},
                        {"ticket_id": {"$in": [ticket_id, str(ticket_id)]}},
                    ],
                    "messages": {"$exists": False},
                }
            )
        )
    )

    combined: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for item in current_messages:
        item = dict(item)
        message_id = str(item.get("message_id", ""))
        if message_id and message_id in seen_ids:
            continue
        if message_id:
            seen_ids.add(message_id)
        combined.append(item)

    for document in legacy_documents:
        item = _normalise_legacy_message(document)
        if item is None:
            continue
        message_id = item["message_id"]
        if message_id in seen_ids:
            continue
        seen_ids.add(message_id)
        combined.append(item)

    combined.sort(key=lambda item: str(item.get("timestamp_utc", "")))
    return combined


async def ping_database() -> None:
    await asyncio.to_thread(client.admin.command, "ping")
