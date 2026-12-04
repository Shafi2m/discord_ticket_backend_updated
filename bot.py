"""Discord support bot with polished ticket panels and live chat forwarding."""

import asyncio
from datetime import datetime, timezone
from typing import Any

import discord

from database import (
    find_ticket,
    list_tickets,
    save_ticket_message,
    set_ticket_severity,
    set_ticket_status,
)
from realtime import websocket_manager


intents = discord.Intents.default()
intents.guild_messages = True
intents.message_content = True


STATUS_PRESENTATION = {
    "open": {
        "label": "🟢 Open",
        "colour": discord.Colour.from_rgb(46, 204, 113),
    },
    "in_progress": {
        "label": "🟡 In Progress",
        "colour": discord.Colour.from_rgb(241, 196, 15),
    },
    "resolved": {
        "label": "✅ Resolved",
        "colour": discord.Colour.from_rgb(88, 101, 242),
    },
    "closed": {
        "label": "🔒 Closed",
        "colour": discord.Colour.from_rgb(116, 127, 141),
    },
}


SEVERITY_PRESENTATION = {
    "low": {
        "label": "🟢 Low",
        "description": "Minor issue; no urgent action needed.",
    },
    "medium": {
        "label": "🟡 Medium",
        "description": "Normal priority; handle in the usual queue.",
    },
    "high": {
        "label": "🟠 High",
        "description": "Significant issue; prioritise this ticket.",
    },
    "critical": {
        "label": "🔴 Critical",
        "description": "Urgent issue; staff attention is needed quickly.",
    },
}


def build_ticket_embed(
    *,
    ticket_id: int | str | None,
    email: str,
    category: str,
    description: str,
    status: str = "open",
    severity: str = "medium",
    guild: discord.Guild | None = None,
    created_at: datetime | None = None,
) -> discord.Embed:
    """Build the consistent ticket panel shown in the ticket channel/thread."""
    status_key = status if status in STATUS_PRESENTATION else "open"
    presentation = STATUS_PRESENTATION[status_key]
    severity_key = severity if severity in SEVERITY_PRESENTATION else "medium"
    severity_presentation = SEVERITY_PRESENTATION[severity_key]
    reference = str(ticket_id) if ticket_id else "Creating ticket..."

    details = description.strip() or "No description provided."
    # The full issue text is also saved in MongoDB. Keep the embed within Discord limits.
    details = details[:4000]

    embed = discord.Embed(
        title=(
            f"🎫  Support Ticket  #{reference}"
            if ticket_id
            else "🎫  New Support Request"
        ),
        description=(
            "**ISSUE DETAILS**\n"
            f"{details}\n\n"
            "Use the controls below to manage this request."
        ),
        colour=presentation["colour"],
        timestamp=created_at or datetime.now(timezone.utc),
    )

    server_icon = guild.icon.url if guild and guild.icon else None
    if server_icon:
        embed.set_author(
            name="SUPPORT DESK  •  CUSTOMER CARE",
            icon_url=server_icon,
        )
    else:
        embed.set_author(
            name="SUPPORT DESK  •  CUSTOMER CARE",
        )

    embed.add_field(
        name="👤  CUSTOMER",
        value=f"`{email[:250]}`",
        inline=True,
    )
    embed.add_field(
        name="📁  CATEGORY",
        value=f"`{category[:100]}`",
        inline=True,
    )
    embed.add_field(
        name="⚠️  SEVERITY",
        value=severity_presentation["label"],
        inline=True,
    )
    embed.add_field(
        name="📌  STATUS",
        value=presentation["label"],
        inline=True,
    )
    embed.add_field(
        name="🔎  TICKET REFERENCE",
        value=f"`{reference}`",
        inline=False,
    )

    if server_icon:
        embed.set_thumbnail(url=server_icon)

    embed.set_footer(
        text="SUPPORT DESK  •  Set severity with the menu • Close or re-open with the button"
    )
    return embed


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


async def notify_ticket_severity(ticket_id: int, severity: str) -> None:
    await websocket_manager.broadcast(
        ticket_id,
        {
            "type": "severity_change",
            "thread_id": str(ticket_id),
            "severity": severity,
        },
    )


class TicketActionView(discord.ui.View):
    """Persistent status menu, conversation link, and close/re-open control."""

    def __init__(
        self,
        thread_id: int,
        status: str = "open",
        guild_id: int | None = None,
        severity: str = "medium",
        *,
        timeout: float | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.thread_id = thread_id
        self.guild_id = guild_id
        self.status = status
        self.severity = (
            severity if severity in SEVERITY_PRESENTATION else "medium"
        )
        self.sync_button_state(status)

        # A link-style button is a useful shortcut and needs no callback.
        if guild_id:
            self.add_item(
                discord.ui.Button(
                    label="Open Conversation",
                    emoji="💬",
                    style=discord.ButtonStyle.link,
                    url=f"https://discord.com/channels/{guild_id}/{thread_id}",
                    row=1,
                )
            )

        # Show the current severity selection in Discord.
        for option in self.severity_select.options:
            option.default = option.value == self.severity

    def sync_button_state(self, status: str) -> None:
        self.status = status
        if status == "closed":
            self.toggle_ticket_button.label = "Re-open Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.success
            self.toggle_ticket_button.emoji = "🔓"
        else:
            self.toggle_ticket_button.label = "Close Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.danger
            self.toggle_ticket_button.emoji = "🔒"

    @staticmethod
    def update_embed_status(
        message: discord.Message,
        new_status: str,
    ) -> discord.Embed | None:
        if not message.embeds:
            return None

        embed = discord.Embed.from_dict(message.embeds[0].to_dict())
        presentation = STATUS_PRESENTATION.get(
            new_status,
            STATUS_PRESENTATION["open"],
        )
        embed.colour = presentation["colour"]

        status_found = False
        for index, field in enumerate(embed.fields):
            if field.name in ("📌  STATUS", "Status"):
                embed.set_field_at(
                    index,
                    name="📌  STATUS",
                    value=presentation["label"],
                    inline=field.inline,
                )
                status_found = True
                break

        if not status_found:
            embed.add_field(
                name="📌  STATUS",
                value=presentation["label"],
                inline=True,
            )

        return embed

    @staticmethod
    def update_embed_severity(
        message: discord.Message,
        new_severity: str,
    ) -> discord.Embed | None:
        if not message.embeds:
            return None

        embed = discord.Embed.from_dict(message.embeds[0].to_dict())
        presentation = SEVERITY_PRESENTATION.get(
            new_severity,
            SEVERITY_PRESENTATION["medium"],
        )

        severity_found = False
        for index, field in enumerate(embed.fields):
            if field.name in ("⚠️  SEVERITY", "SEVERITY", "Severity"):
                embed.set_field_at(
                    index,
                    name="⚠️  SEVERITY",
                    value=presentation["label"],
                    inline=True,
                )
                severity_found = True
                break

        if not severity_found:
            embed.add_field(
                name="⚠️  SEVERITY",
                value=presentation["label"],
                inline=True,
            )

        return embed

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

    async def update_ticket_panels(
        self,
        interaction: discord.Interaction,
        *,
        status: str | None = None,
        severity: str | None = None,
    ) -> None:
        """Refresh both ticket panels while keeping status and severity separate."""
        ticket = await find_ticket(self.thread_id) or {}
        current_status = status or ticket.get("status", self.status)
        current_severity = severity or ticket.get("severity", self.severity)
        self.sync_button_state(current_status)
        self.severity = current_severity

        thread = await self.get_discord_thread(interaction)
        guild_id = thread.guild.id if thread else self.guild_id

        targets: dict[int, discord.Message] = {}
        if interaction.message:
            targets[interaction.message.id] = interaction.message

        if thread:
            starter_id = int(
                ticket.get("starter_message_id") or self.thread_id
            )
            if thread.parent_id:
                try:
                    parent = await interaction.client.fetch_channel(thread.parent_id)
                    if isinstance(parent, discord.TextChannel):
                        starter = await parent.fetch_message(starter_id)
                        targets[starter.id] = starter
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass

            thread_message_id = ticket.get("thread_message_id")
            if thread_message_id:
                try:
                    thread_panel = await thread.fetch_message(int(thread_message_id))
                    targets[thread_panel.id] = thread_panel
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass

        for panel in targets.values():
            embed = None

            if status is not None:
                embed = self.update_embed_status(panel, current_status)

            if severity is not None:
                embed = self.update_embed_severity(panel, current_severity)

            refreshed_view = TicketActionView(
                self.thread_id,
                current_status,
                guild_id=guild_id,
                severity=current_severity,
                timeout=None,
            )
            await panel.edit(
                embed=embed if embed else discord.utils.MISSING,
                view=refreshed_view,
            )
            interaction.client.add_view(
                refreshed_view,
                message_id=panel.id,
            )

    @discord.ui.select(
        placeholder="⚠️  Set ticket severity...",
        custom_id="ticket:severity",
        min_values=1,
        max_values=1,
        row=0,
        options=[
            discord.SelectOption(
                label="Low",
                value="low",
                description="Minor issue; no urgent action needed.",
                emoji="🟢",
            ),
            discord.SelectOption(
                label="Medium",
                value="medium",
                description="Normal priority; handle in the usual queue.",
                emoji="🟡",
                default=True,
            ),
            discord.SelectOption(
                label="High",
                value="high",
                description="Significant issue; prioritise this ticket.",
                emoji="🟠",
            ),
            discord.SelectOption(
                label="Critical",
                value="critical",
                description="Urgent issue; staff attention is needed quickly.",
                emoji="🔴",
            ),
        ],
    )
    async def severity_select(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select,
    ) -> None:
        await interaction.response.defer()
        chosen_severity = select.values[0]

        await set_ticket_severity(self.thread_id, chosen_severity)
        await notify_ticket_severity(self.thread_id, chosen_severity)
        self.severity = chosen_severity
        await self.update_ticket_panels(
            interaction,
            severity=chosen_severity,
        )

        label = SEVERITY_PRESENTATION[chosen_severity]["label"]
        await interaction.followup.send(
            f"Updated ticket **#{self.thread_id}** severity to **{label}**.",
            ephemeral=True,
        )

    @discord.ui.button(
        label="Close Ticket",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="ticket:toggle",
        row=1,
    )
    async def toggle_ticket_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.defer()

        ticket = await find_ticket(self.thread_id)
        current_status = ticket.get("status", "open") if ticket else "open"
        closing = current_status != "closed"
        new_status = "closed" if closing else "open"

        await set_ticket_status(self.thread_id, new_status)
        await notify_ticket_status(self.thread_id, new_status)
        await self.update_ticket_panels(
            interaction,
            status=new_status,
        )

        thread = await self.get_discord_thread(interaction)
        if thread:
            try:
                if closing:
                    if thread.archived:
                        await thread.edit(archived=False)
                    await thread.send(
                        f"🔒 **Ticket closed** by {interaction.user.mention}.",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    await thread.edit(archived=True, locked=True)
                else:
                    await thread.edit(archived=False, locked=False)
                    await thread.send(
                        f"🔓 **Ticket re-opened** by {interaction.user.mention}.",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
            except discord.Forbidden:
                print(f"Missing permissions to update thread {self.thread_id}")
            except discord.HTTPException as exc:
                print(f"Thread update failed for {self.thread_id}: {exc}")

        action = "Closed" if closing else "Re-opened"
        await interaction.followup.send(
            f"{action} ticket **#{self.thread_id}**.",
            ephemeral=True,
        )


class TicketBot(discord.Client):
    async def setup_hook(self) -> None:
        print("Restoring persistent ticket controls...")
        ticket_records = await list_tickets()

        for ticket in ticket_records:
            thread_id = int(ticket["ticket_id"])
            status = ticket.get("status", "open")
            severity = ticket.get("severity", "medium")

            try:
                thread = await self.fetch_channel(thread_id)
                if not isinstance(thread, discord.Thread):
                    continue

                guild_id = thread.guild.id
                panel_view = TicketActionView(
                    thread_id,
                    status,
                    guild_id=guild_id,
                    severity=severity,
                    timeout=None,
                )

                # The parent ticket message ID is the same as the thread ID.
                self.add_view(panel_view, message_id=thread_id)

                if thread.parent_id:
                    parent = await self.fetch_channel(thread.parent_id)
                    if isinstance(parent, discord.TextChannel):
                        starter = await parent.fetch_message(thread_id)
                        await starter.edit(
                            view=TicketActionView(
                                thread_id,
                                status,
                                guild_id=guild_id,
                                severity=severity,
                                timeout=None,
                            )
                        )

                # Restore the controls on the copy posted inside the thread.
                thread_message_id = ticket.get("thread_message_id")
                if thread_message_id:
                    thread_view = TicketActionView(
                        thread_id,
                        status,
                        guild_id=guild_id,
                        severity=severity,
                        timeout=None,
                    )
                    self.add_view(
                        thread_view,
                        message_id=int(thread_message_id),
                    )
                    thread_message = await thread.fetch_message(
                        int(thread_message_id)
                    )
                    await thread_message.edit(view=thread_view)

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
    # Website-originated messages are saved and broadcast by the WebSocket route.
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
