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

client = discord.Client(intents=intents)


# --------------------------------------------------
# LIVE TICKET MESSAGE QUEUES
# --------------------------------------------------

thread_queues: dict[int, list[asyncio.Queue]] = defaultdict(list)
# --------------------------------------------------
# JSON MESSAGE STORAGE
# --------------------------------------------------


message_file_lock = asyncio.Lock()

async def notify_ticket_status(thread_id: int, status: str) -> None:
    payload = {
        "type": "status_change",
        "thread_id": str(thread_id),
        "status": status,
    }

    for queue in list(thread_queues.get(thread_id, [])):
        await queue.put(payload)


# --------------------------------------------------
# DATABASE HELPERS
# --------------------------------------------------

async def get_ticket(thread_id: int):
    return await asyncio.to_thread(
        db.tickets.find_one,
        {"ticket_id": thread_id}
    )


async def update_ticket(thread_id: int, status: str):
    return await asyncio.to_thread(
        db.tickets.update_one,
        {"ticket_id": thread_id},
        {"$set": {"status": status}}
    )


async def get_all_tickets():
    return await asyncio.to_thread(
        lambda: list(db.tickets.find({}))
    )


# --------------------------------------------------
# DISCORD BOT
# --------------------------------------------------

class TicketBot(discord.Client):

    async def setup_hook(self):
        print("Restoring persistent ticket views...")

        try:
            tickets = await get_all_tickets()

            for ticket in tickets:
                thread_id = ticket["ticket_id"]
                status = ticket.get("status", "open")

                # Restore the original ticket message.
                parent_view = TicketActionView(
                    thread_id=thread_id,
                    status=status,
                    timeout=None
                )

                # The starter message ID is the thread ID.
                self.add_view(
                    parent_view,
                    message_id=thread_id
                )

                try:
                    # Retrieve the existing Discord thread.
                    thread = await self.fetch_channel(thread_id)

                    if not isinstance(thread, discord.Thread):
                        continue

                    # Update the original ticket message with
                    # persistent component IDs.
                    if thread.parent_id:
                        parent_channel = await self.fetch_channel(
                            thread.parent_id
                        )

                        starter_message = await parent_channel.fetch_message(
                            thread_id
                        )

                        await starter_message.edit(
                            view=TicketActionView(
                                thread_id=thread_id,
                                status=status,
                                timeout=None
                            )
                        )

                    print(f"Restored ticket #{thread_id}")

                except discord.NotFound:
                    print(f"Ticket thread {thread_id} no longer exists.")

                except discord.Forbidden:
                    print(
                        f"Missing permissions to restore ticket {thread_id}"
                    )

                except discord.HTTPException as exc:
                    print(
                        f"Discord error restoring {thread_id}: {exc}"
                    )

            print(f"Finished restoring {len(tickets)} ticket records.")

        except Exception as exc:
            print(f"Failed to restore persistent views: {exc}")
            raise


bot = TicketBot(intents=intents)


# --------------------------------------------------
# TICKET ACTION VIEW
# --------------------------------------------------

class TicketActionView(discord.ui.View):

    def __init__(
        self,
        thread_id: int,
        status: str = "open",
        *,
        timeout: float | None = None
    ):
        super().__init__(timeout=timeout)

        self.thread_id = thread_id
        self._sync_button_state(status)

    def _sync_button_state(self, status: str):

        if status in ("open", "in_progress"):
            self.toggle_ticket_button.label = "Close Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.danger

        else:
            self.toggle_ticket_button.label = "Re-open Ticket"
            self.toggle_ticket_button.style = discord.ButtonStyle.success

    def _update_embed_status(
        self,
        message: discord.Message,
        new_status: str
    ) -> discord.Embed | None:

        if not message.embeds:
            return None

        embed = message.embeds[0]

        for i, field in enumerate(embed.fields):

            if field.name == "Status":

                embed.set_field_at(
                    i,
                    name="Status",
                    value=new_status.replace("_", " ").title(),
                    inline=field.inline
                )

                break

        return embed

    # --------------------------------------------------
    # STATUS DROPDOWN
    # --------------------------------------------------

    @discord.ui.select(
        placeholder="Set ticket status...",
        custom_id="ticket:status",
        min_values=1,
        max_values=1,
        options=[
            discord.SelectOption(
                label="Open",
                value="open",
                description="Ticket is active"
            ),
            discord.SelectOption(
                label="In Progress",
                value="in_progress",
                description="Staff is working on it"
            ),
            discord.SelectOption(
                label="Resolved",
                value="resolved",
                description="Issue is fixed"
            ),
        ],
    )
    async def status_select(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select
    ):

        # Acknowledge immediately to avoid Discord timeouts.
        await interaction.response.defer()

        chosen_status = select.values[0]

        await update_ticket(self.thread_id, chosen_status)

        await notify_ticket_status(
            self.thread_id,
            chosen_status
        )

        self._sync_button_state(chosen_status)

        embed = self._update_embed_status(
            interaction.message,
            chosen_status
        )

        await interaction.message.edit(
            embed=embed if embed else discord.utils.MISSING,
            view=self
        )

        await interaction.followup.send(
            f"Ticket <#{self.thread_id}> status set to "
            f"**{chosen_status}** by {interaction.user.mention}."
        )

    # --------------------------------------------------
    # CLOSE / RE-OPEN BUTTON
    # --------------------------------------------------

    @discord.ui.button(
        label="Close Ticket",
        style=discord.ButtonStyle.danger,
        custom_id="ticket:toggle"
    )
    async def toggle_ticket_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):

        # Acknowledge immediately.
        await interaction.response.defer()

        ticket = await get_ticket(self.thread_id)

        current_status = (
            ticket.get("status", "open")
            if ticket else "open"
        )

        thread = (
            interaction.channel
            if isinstance(interaction.channel, discord.Thread)
            else None
        )

        if thread is None and interaction.guild:

            thread = interaction.guild.get_thread(
                self.thread_id
            )

            if thread is None:

                try:
                    fetched = await bot.fetch_channel(
                        self.thread_id
                    )

                    if isinstance(fetched, discord.Thread):
                        thread = fetched

                except discord.HTTPException:
                    thread = None

        # --------------------------------------------------
        # CLOSE TICKET
        # --------------------------------------------------

        if current_status in ("open", "in_progress"):

            new_status = "closed"

            await update_ticket(
                self.thread_id,
                new_status
            )

            await notify_ticket_status(
                self.thread_id,
                new_status
            )

            self._sync_button_state(new_status)

            embed = self._update_embed_status(
                interaction.message,
                new_status
            )

            await interaction.message.edit(
                embed=embed if embed else discord.utils.MISSING,
                view=self
            )

            if thread:

                try:
                    if thread.archived:
                        await thread.edit(archived=False)

                    await thread.send(
                        f"Ticket closed by {interaction.user.mention}."
                    )

                    await thread.edit(
                        archived=True,
                        locked=True
                    )

                except discord.Forbidden:
                    print(
                        f"Missing permissions to close thread {self.thread_id}"
                    )

                except discord.HTTPException as exc:
                    print(f"Thread closing error: {exc}")

            await interaction.followup.send(
                f"Closed ticket <#{self.thread_id}>."
            )

        # --------------------------------------------------
        # RE-OPEN TICKET
        # --------------------------------------------------

        else:

            new_status = "open"

            await update_ticket(
                self.thread_id,
                new_status
            )

            await notify_ticket_status(
                self.thread_id,
                new_status
            )

            self._sync_button_state(new_status)

            embed = self._update_embed_status(
                interaction.message,
                new_status
            )

            await interaction.message.edit(
                embed=embed if embed else discord.utils.MISSING,
                view=self
            )

            if thread:

                try:
                    await thread.edit(
                        archived=False,
                        locked=False
                    )

                    await thread.send(
                        f"Ticket re-opened by {interaction.user.mention}."
                    )

                except discord.Forbidden:
                    print(
                        f"Missing permissions to reopen thread {self.thread_id}"
                    )

                except discord.HTTPException as exc:
                    print(f"Thread reopening error: {exc}")

            await interaction.followup.send(
                f"Re-opened ticket <#{self.thread_id}>."
            )


# --------------------------------------------------
# BOT ERROR LOGGING
# --------------------------------------------------

def log_bot_crash(task: asyncio.Task):

    if task.cancelled():
        return

    exception = task.exception()

    if exception:
        print("Bot crashed with exception:", repr(exception))


# --------------------------------------------------
# BOT EVENTS
# --------------------------------------------------

@bot.event
async def on_ready():

    print(
        f"Logged in as {bot.user.name} ({bot.user.id})"
    )

    print("Ticket system is ready.")





@bot.event
async def on_message(message):
    print(message.content)

    if not isinstance(message.channel, discord.Thread):
        return

    if message.author.bot:
        return

    ticket = await get_ticket(message.channel.id)

    if not ticket:
        return

    created_at = message.created_at

    message_record = {
        "message": message.content,
        "author": str(message.author),
        "author_id": str(message.author.id),
        "timestamp_utc": created_at.isoformat(),
        "message_id": str(message.id)
    }

    try:
        await asyncio.to_thread(
            db.messages.update_one,
            {"ticket_id": message.channel.id},
            {
                "$push": {
                    "messages": message_record
                }
            },
            upsert=True
        )

        print(f"Added message to ticket #{message.channel.id}")

    except Exception as exc:
        print(f"MongoDB message save failed: {exc}")


