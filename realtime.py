
"""WebSocket connection manager."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket


@dataclass(eq=False)
class ConnectedClient:
    websocket: WebSocket

    send_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock
    )

    async def send_json(self, payload: dict[str, Any]):
        async with self.send_lock:
            await self.websocket.send_json(payload)


class WebSocketManager:

    def __init__(self):
        self.connections = {}
        self.connections_lock = asyncio.Lock()

    async def connect(
        self,
        websocket: WebSocket,
        ticket_id: int,
        already_accepted: bool = False
    ):
        # Accept the connection unless the endpoint already accepted it.
        if not already_accepted:
            await websocket.accept()

        client = ConnectedClient(
            websocket=websocket
        )

        async with self.connections_lock:
            self.connections.setdefault(
                ticket_id,
                set()
            ).add(client)

        print(f"WebSocket connected to ticket #{ticket_id}")

        return client

    async def disconnect(
        self,
        client: ConnectedClient,
        ticket_id: int
    ):
        async with self.connections_lock:

            ticket_clients = self.connections.get(ticket_id)

            if ticket_clients:
                ticket_clients.discard(client)

                if not ticket_clients:
                    self.connections.pop(ticket_id, None)

        print(f"WebSocket disconnected from ticket #{ticket_id}")

    async def broadcast(
        self,
        ticket_id: int,
        payload: dict[str, Any]
    ):
        async with self.connections_lock:
            clients = list(
                self.connections.get(ticket_id, set())
            )

        if not clients:
            return

        results = await asyncio.gather(
            *[
                client.send_json(payload)
                for client in clients
            ],
            return_exceptions=True
        )

        for client, result in zip(clients, results):

            if isinstance(result, Exception):
                print(
                    f"WebSocket broadcast failed: {result}"
                )

                await self.disconnect(
                    client,
                    ticket_id
                )


# Shared WebSocket manager used by bot.py and tickets_routes.py
websocket_manager = WebSocketManager()
