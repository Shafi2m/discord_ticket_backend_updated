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
    # Keep the original console output.
    print(message.content)

    # Only archive messages sent in ticket threads.
    if not isinstance(message.channel, discord.Thread):
        return

    # Ignore bot messages.
    if message.author.bot:
        return

    # Confirm this thread belongs to a ticket in the project's database.
    ticket = await get_ticket(message.channel.id)
    if not ticket:
        return

    # Discord timestamps are timezone-aware; store ISO format in UTC.
    created_at = message.created_at

    record = {
        "ticket_number": str(message.channel.id),
        "date": created_at.strftime("%Y-%m-%d"),
        "time": created_at.strftime("%H:%M:%S"),
        "timestamp_utc": created_at.isoformat(),
        "message": message.content,
        "author": str(message.author),
        "author_id": str(message.author.id),
        "message_id": str(message.id)
    }

    # Read, append, and write while holding a lock so concurrent messages
    # don't overwrite each other's records.
    async with message_file_lock:
        try:
            if MESSAGE_LOG_PATH.exists():
                with MESSAGE_LOG_PATH.open("r", encoding="utf-8") as file:
                    records = json.load(file)
                if not isinstance(records, list):
                    records = []
            else:
                records = []
        except (json.JSONDecodeError, OSError) as exc:
            print(f"Could not read ticket_messages.json: {exc}")
            records = []

        records.append(record)

        try:
            with MESSAGE_LOG_PATH.open("w", encoding="utf-8") as file:
                json.dump(records, file, indent=4, ensure_ascii=False)
        except OSError as exc:
            print(f"Could not save ticket message to JSON: {exc}")
            return

    print(f"Saved message for ticket #{message.channel.id}")
