"""Discord ticket bot, persistent controls, and Discord-to-website messaging."""

import asyncio
from typing import Any

import discord

from database import (
    find_ticket,
    list_tickets,
    save_ticket_message,
    set_ticket_status,
)
from realtime import websocket_manager


intents = discord.Intents.default()
intents.guild_messages = True
intents.message_content = True


async def notify_ticket_status(ticket_id: int, status: str) -> None:
    await websocket_manager.broadcast(
        ticket_id,
        {
            "type": "status_change",
            "thread_id": str(ticket_id),
            "status": status,
        },
    )


async def notify_ticket_message(ticket_id: int, message: dict[str, Any]) -> None:
    await websocket_manager.broadcast(
        ticket_id,
        {
            "type": "new_message",
            "thread_id": str(ticket_id),
            "message": message,
        },
    )


class TicketActionView(discord.ui.View):
    """Persistent status dropdown and close/re-open button for each ticket."""

    def __init__(
        self,
        thread_id: int,
        status: str = "open",
        *,
        timeout: float | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.thread_id = thread_id
        self.sync_button_state(status)

    def sync_button_state(self, status: str) -> None:
        if status in ("open", "in_progress"):
            self.toggle_ticket_button.label = "Close Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.danger
        else:
            self.toggle_ticket_button.label = "Re-open Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.success

    @staticmethod
    def update_embed_status(
        message: discord.Message,
        new_status: str,
    ) -> discord.Embed | None:
        if not message.embeds:
            return None

        embed = discord.Embed.from_dict(message.embeds[0].to_dict())
        for index, field in enumerate(embed.fields):
            if field.name == "Status":
                embed.set_field_at(
                    index,
                    name="Status",
                    value=new_status.replace("_", " ").title(),
                    inline=field.inline,
                )
                return embed
        return embed

    async def update_interaction_message(
        self,
        interaction: discord.Interaction,
        status: str,
    ) -> None:
        self.sync_button_state(status)
        embed = self.update_embed_status(interaction.message, status)
        await interaction.message.edit(
            embed=embed if embed else discord.utils.MISSING,
            view=self,
        )

    @discord.ui.select(
        placeholder="Set ticket status...",
        custom_id="ticket:status",
        min_values=1,
        max_values=1,
        options=[
            discord.SelectOption(
                label="Open",
                value="open",
                description="Ticket is active",
            ),
            discord.SelectOption(
                label="In Progress",
                value="in_progress",
                description="Staff is working on it",
            ),
            discord.SelectOption(
                label="Resolved",
                value="resolved",
                description="Issue is fixed",
            ),
        ],
    )
    async def status_select(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select,
    ) -> None:
        await interaction.response.defer()
        chosen_status = select.values[0]

        await set_ticket_status(self.thread_id, chosen_status)
        await notify_ticket_status(self.thread_id, chosen_status)
        await self.update_interaction_message(interaction, chosen_status)

        await interaction.followup.send(
            f"Ticket <#{self.thread_id}> status set to **{chosen_status}** "
            f"by {interaction.user.mention}.",
            ephemeral=True,
        )

    async def get_discord_thread(
        self,
        interaction: discord.Interaction,
    ) -> discord.Thread | None:
        if isinstance(interaction.channel, discord.Thread):
            return interaction.channel

        if interaction.guild:
            cached = interaction.guild.get_thread(self.thread_id)
            if cached:
                return cached

        try:
            channel = await interaction.client.fetch_channel(self.thread_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

        return channel if isinstance(channel, discord.Thread) else None

    @discord.ui.button(
        label="Close Ticket",
        style=discord.ButtonStyle.danger,
        custom_id="ticket:toggle",
    )
    async def toggle_ticket_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.defer()

        ticket = await find_ticket(self.thread_id)
        current_status = ticket.get("status", "open") if ticket else "open"
        closing = current_status in ("open", "in_progress")
        new_status = "closed" if closing else "open"

        await set_ticket_status(self.thread_id, new_status)
        await notify_ticket_status(self.thread_id, new_status)
        await self.update_interaction_message(interaction, new_status)

        thread = await self.get_discord_thread(interaction)
        if thread:
            try:
                if closing:
                    if thread.archived:
                        await thread.edit(archived=False)
                    await thread.send(
                        f"Ticket closed by {interaction.user.mention}.",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    await thread.edit(archived=True, locked=True)
                else:
                    await thread.edit(archived=False, locked=False)
                    await thread.send(
                        f"Ticket re-opened by {interaction.user.mention}.",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
            except discord.Forbidden:
                print(f"Missing permissions to update thread {self.thread_id}")
            except discord.HTTPException as exc:
                print(f"Thread update failed for {self.thread_id}: {exc}")

        action = "Closed" if closing else "Re-opened"
        await interaction.followup.send(
            f"{action} ticket <#{self.thread_id}>.",
            ephemeral=True,
        )


class TicketBot(discord.Client):
    async def setup_hook(self) -> None:
        print("Restoring persistent ticket controls...")
        ticket_records = await list_tickets()

        for ticket in ticket_records:
            thread_id = int(ticket["ticket_id"])
            status = ticket.get("status", "open")
            view = TicketActionView(thread_id, status, timeout=None)

            # The parent ticket message ID is the same as the thread ID.
            self.add_view(view, message_id=thread_id)

            try:
                thread = await self.fetch_channel(thread_id)
                if not isinstance(thread, discord.Thread):
                    continue

                if thread.parent_id:
                    parent = await self.fetch_channel(thread.parent_id)
                    if isinstance(parent, discord.TextChannel):
                        starter = await parent.fetch_message(thread_id)
                        await starter.edit(
                            view=TicketActionView(
                                thread_id,
                                status,
                                timeout=None,
                            )
                        )

                # Also restore the controls on the copy posted inside the thread.
                thread_message_id = ticket.get("thread_message_id")
                if thread_message_id:
                    self.add_view(
                        TicketActionView(thread_id, status, timeout=None),
                        message_id=int(thread_message_id),
                    )
                    thread_message = await thread.fetch_message(
                        int(thread_message_id)
                    )
                    await thread_message.edit(
                        view=TicketActionView(
                            thread_id,
                            status,
                            timeout=None,
                        )
                    )

                print(f"Restored ticket #{thread_id}")

            except discord.NotFound:
                print(f"Ticket thread {thread_id} no longer exists.")
            except discord.Forbidden:
                print(f"Missing permissions to restore ticket {thread_id}")
            except discord.HTTPException as exc:
                print(f"Discord error restoring {thread_id}: {exc}")

        print(f"Finished restoring {len(ticket_records)} ticket records.")


bot = TicketBot(intents=intents)


@bot.event
async def on_ready() -> None:
    print(f"Logged in as {bot.user} ({bot.user.id})")
    print("Discord ticket system is ready.")


@bot.event
async def on_message(message: discord.Message) -> None:
    # Ignore the bot's own messages and other bots. Website-originated messages
    # are already stored and broadcast by the WebSocket route.
    if message.author.bot:
        return

    if not isinstance(message.channel, discord.Thread):
        return

    ticket = await find_ticket(message.channel.id)
    if not ticket:
        return

    attachments = [
        {
            "filename": attachment.filename,
            "url": attachment.url,
            "content_type": attachment.content_type,
            "size": attachment.size,
        }
        for attachment in message.attachments
    ]
    text = message.content.strip()

    if not text and not attachments:
        return

    message_record = {
        "message": text or "Sent an attachment",
        "author": str(message.author.display_name),
        "author_id": str(message.author.id),
        "sender": "staff",
        "timestamp_utc": message.created_at.isoformat(),
        "message_id": str(message.id),
        "attachments": attachments,
    }

    try:
        await save_ticket_message(message.channel.id, message_record)
        await notify_ticket_message(message.channel.id, message_record)
        print(f"Saved staff reply for ticket #{message.channel.id}")
    except Exception as exc:
        print(f"Could not save Discord message: {type(exc).__name__}: {exc}")


def log_bot_crash(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exception = task.exception()
    if exception:
        print("Discord bot stopped with an exception:", repr(exception))
