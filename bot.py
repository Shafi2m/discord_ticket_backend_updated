import asyncio
from collections import defaultdict
import os

import discord
from dotenv import load_dotenv

from database import db

load_dotenv()
discord_token = os.getenv("DISCORD_BOT_TOKEN")

intents = discord.Intents.default()
intents.message_content = True
bot = discord.Client(intents=intents)

thread_queues: dict[int, list[asyncio.Queue]] = defaultdict(list)


async def notify_ticket_status(thread_id: int, status: str) -> None:
    payload = {
        "type": "status_change",
        "thread_id": str(thread_id),
        "status": status,
    }
    for queue in list(thread_queues.get(thread_id, [])):
        await queue.put(payload)


class TicketActionView(discord.ui.View):
    def __init__(self, thread_id: int, *, timeout: float | None = None):
        super().__init__(timeout=timeout)
        self.thread_id = thread_id
        self._sync_button_state()

    def _sync_button_state(self, status: str | None = None):
        """Helper to set button label and color based on ticket status."""
        if status is None:
            ticket = db.tickets.find_one({"ticket_id": self.thread_id})
            status = ticket.get("status", "open") if ticket else "open"

        if status in ("open", "in_progress"):
            self.toggle_ticket_button.label = "Close Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.danger
        else:
            self.toggle_ticket_button.label = "Re-open Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.success

    def _update_embed_status(self, message: discord.Message, new_status: str) -> discord.Embed | None:
        """Helper to update the Status field in the message embed if present."""
        if not message.embeds:
            return None
        embed = message.embeds[0]
        for i, field in enumerate(embed.fields):
            if field.name == "Status":
                embed.set_field_at(i, name="Status", value=new_status.replace("_", " ").title(), inline=field.inline)
                break
        return embed

    @discord.ui.select(
        placeholder="Set ticket status...",
        min_values=1,
        max_values=1,
        options=[
            discord.SelectOption(label="Open", value="open", description="Ticket is active"),
            discord.SelectOption(label="In Progress", value="in_progress", description="Staff is working on it"),
            discord.SelectOption(label="Resolved", value="resolved", description="Issue is fixed"),
        ],
    )
    async def status_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        chosen_status = select.values[0]

        # Update database and active streams
        db.tickets.update_one({"ticket_id": self.thread_id}, {"$set": {"status": chosen_status}})
        await notify_ticket_status(self.thread_id, chosen_status)

        # Update button label to match new status and update embed
        self._sync_button_state(chosen_status)
        embed = self._update_embed_status(interaction.message, chosen_status)
        if embed:
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.edit_message(view=self)

        await interaction.followup.send(
            f"Ticket <#{self.thread_id}> status set to **{chosen_status}** by {interaction.user.mention}."
        )

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.danger)
    async def toggle_ticket_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        ticket = db.tickets.find_one({"ticket_id": self.thread_id})
        current_status = ticket.get("status", "open") if ticket else "open"
        thread = interaction.channel if isinstance(interaction.channel, discord.Thread) else (
            interaction.guild.get_thread(self.thread_id) if interaction.guild else None
        )

        if current_status in ("open", "in_progress"):
            # --- CLOSE TICKET ---
            new_status = "closed"
            db.tickets.update_one({"ticket_id": self.thread_id}, {"$set": {"status": new_status}})
            await notify_ticket_status(self.thread_id, new_status)

            self._sync_button_state(new_status)
            embed = self._update_embed_status(interaction.message, new_status)
            if embed:
                await interaction.response.edit_message(embed=embed, view=self)
            else:
                await interaction.response.edit_message(view=self)

            if thread:
                await thread.send(f"Ticket closed by {interaction.user.mention}.")
                try:
                    await thread.edit(archived=True, locked=True)
                except discord.Forbidden:
                    pass
            await interaction.followup.send(f"Closed ticket <#{self.thread_id}>.")

        else:
            # --- RE-OPEN TICKET ---
            new_status = "in-progress"
            db.tickets.update_one({"ticket_id": self.thread_id}, {"$set": {"status": new_status}})
            await notify_ticket_status(self.thread_id, new_status)

            self._sync_button_state(new_status)
            embed = self._update_embed_status(interaction.message, new_status)
            if embed:
                await interaction.response.edit_message(embed=embed, view=self)
            else:
                await interaction.response.edit_message(view=self)

            if thread:
                try:
                    await thread.edit(archived=False, locked=False)
                except discord.Forbidden:
                    pass
                await thread.send(f"Ticket re-opened by {interaction.user.mention}.")
            await interaction.followup.send(f"Re-opened ticket <#{self.thread_id}>.")


def log_bot_crash(task: asyncio.Task):
    if not task.cancelled() and task.exception():
        print("Bot crashed with exception: ", repr(task.exception()))


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user.name} ({bot.user.id})")


@bot.event
async def on_message(message: discord.Message):
    if message.author == bot.user:
        return

    if not isinstance(message.channel, discord.Thread):
        return

    is_ticket = db.tickets.find_one(
        {"ticket_id": message.channel.id, "status": {"$ne": "closed"}}
    )

    print(
        "DEBUG on_message:",
        "author=", message.author.id,
        "channel_type=", type(message.channel),
        "channel_id=", message.channel.id,
        "tracked=", bool(is_ticket),
        "queues=", len(thread_queues.get(message.channel.id, [])),
    )

    if is_ticket:
        payload = {
            "thread_id": message.channel.id,
            "message_id": message.id,
            "author": message.author.display_name,
            "author_id": message.author.id,
            "content": message.content,
            "attachments": [att.url for att in message.attachments],
            "created_at": message.created_at.isoformat(),
        }
        for queue in thread_queues.get(message.channel.id, []):
            await queue.put(payload)
