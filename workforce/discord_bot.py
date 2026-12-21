"""Optional Discord gateway for the local workforce worker.

One bot identity is used. Employee replies are visibly attributed with embeds;
no alternate bot users or administrator permissions are requested.
"""
import asyncio
import os
import sqlite3
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import agents


CHANNELS = {
    "command-center": "Command center and task intake",
    "office": "Worker status and activity",
    "meetings": "Internal meeting notes",
    "research": "Researcher deliverables",
    "development": "Developer deliverables",
    "design": "Designer deliverables",
    "legal-and-qa": "Legal and quality review",
    "marketing": "Marketing deliverables",
    "finance": "Finance deliverables",
    "daily-reports": "Daily workforce reports",
    "approvals": "Owner approval queue",
    "system-status": "Worker and provider status",
}
EMPLOYEE_CHANNEL = {"ceo": "command-center", "researcher": "research", "developer": "development",
                    "designer": "design", "legal": "legal-and-qa", "marketing": "marketing",
                    "finance": "finance"}
ROLE_NAME = {"legal": "legal-and-qa"}
CHANNEL_CATEGORY = {"command-center": "Workforce HQ", "office": "Workforce HQ", "meetings": "Workforce HQ",
                    "research": "Workforce HQ - Departments", "development": "Workforce HQ - Departments",
                    "design": "Workforce HQ - Departments", "legal-and-qa": "Workforce HQ - Departments",
                    "marketing": "Workforce HQ - Departments", "finance": "Workforce HQ - Departments",
                    "daily-reports": "Workforce HQ - Operations", "approvals": "Workforce HQ - Operations",
                    "system-status": "Workforce HQ - Operations"}


def _settings() -> tuple[str, int, int]:
    token = os.getenv("DISCORD_BOT_TOKEN", "")
    guild_id = int(os.getenv("DISCORD_GUILD_ID", "0"))
    owner_id = int(os.getenv("DISCORD_OWNER_ID", "0"))
    if not token or guild_id <= 0 or owner_id <= 0:
        raise RuntimeError("set DISCORD_BOT_TOKEN, DISCORD_GUILD_ID, and DISCORD_OWNER_ID")
    return token, guild_id, owner_id


async def run_discord(poll_seconds: float = 5) -> None:
    try:
        import discord
        from discord import app_commands
    except ImportError as error:
        raise RuntimeError("install workforce/requirements.txt to enable Discord") from error

    token, guild_id, owner_id = _settings()
    intents = discord.Intents.default()
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)
    guild_ref = discord.Object(id=guild_id)
    channel_cache: dict[str, int] = {}
    report_task: asyncio.Task | None = None

    def owner_ok(interaction: discord.Interaction) -> bool:
        return (interaction.guild is not None and interaction.guild.id == guild_id
                and interaction.guild.owner_id == owner_id and interaction.user.id == owner_id)

    async def ensure_server(guild: discord.Guild) -> None:
        if guild.owner_id != owner_id:
            raise RuntimeError("DISCORD_OWNER_ID does not match the configured server owner")
        role_names = [ROLE_NAME.get(role, role) for role in agents.ROLES]
        missing_roles = [name for name in ["king", *role_names]
                         if not discord.utils.get(guild.roles, name=name)]
        if len(guild.roles) + len(missing_roles) + 1 > 100:
            raise RuntimeError("Discord channel permission overwrite limit prevents a private owner-only workspace")
        for role_name in ["king", *role_names]:
            if not discord.utils.get(guild.roles, name=role_name):
                await guild.create_role(name=role_name, permissions=discord.Permissions.none(),
                                        mentionable=False, reason="Workforce HQ idempotent setup")
        king = discord.utils.get(guild.roles, name="king")
        if king is None:
            raise RuntimeError("could not create or resolve the king role")
        owner = guild.get_member(owner_id) or await guild.fetch_member(owner_id)
        if king and king not in owner.roles:
            await owner.add_roles(king, reason="Verified by Discord guild owner_id")
        bot_member = guild.me
        if bot_member is None:
            bot_member = await guild.fetch_member(client.user.id)
        private_access = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            king: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            bot_member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                                    embed_links=True, manage_channels=True),
        }
        for role in guild.roles:
            if role not in {guild.default_role, king}:
                private_access[role] = discord.PermissionOverwrite(view_channel=False)
        categories = {}
        for category_name in set(CHANNEL_CATEGORY.values()):
            category = discord.utils.get(guild.categories, name=category_name)
            if category is None:
                category = await guild.create_category(category_name, overwrites=private_access,
                                                       reason="Workforce HQ idempotent setup")
            else:
                await category.edit(overwrites=private_access,
                                    reason="Keep workforce data private to owner and bot")
            categories[category_name] = category
        for name, topic in CHANNELS.items():
            channel = discord.utils.get(guild.text_channels, name=name)
            if channel is None:
                channel = await guild.create_text_channel(name, category=categories[CHANNEL_CATEGORY[name]], topic=topic,
                                                          overwrites=private_access,
                                                          reason="Workforce HQ idempotent setup")
            else:
                await channel.edit(overwrites=private_access,
                                   reason="Keep workforce data private to owner and bot")
            channel_cache[name] = channel.id

    async def owner_denied(interaction: discord.Interaction) -> bool:
        if owner_ok(interaction):
            return False
        await interaction.response.send_message("Only the verified server owner can use workforce controls.", ephemeral=True)
        return True

    @tree.command(name="task", description="Queue work for one employee", guild=guild_ref)
    @app_commands.describe(employee="Employee role", instruction="Bounded task description")
    @app_commands.choices(employee=[app_commands.Choice(name=r.title(), value=r) for r in agents.ROLES])
    async def task_command(interaction: discord.Interaction, employee: app_commands.Choice[str], instruction: str) -> None:
        if await owner_denied(interaction):
            return
        try:
            conn = agents.db()
            task_id = agents.enqueue(conn, employee.value, instruction)
            conn.close()
            await interaction.response.send_message(f"Queued #{task_id} for **{employee.name}**. Work starts when the local worker is running.", ephemeral=True)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @tree.command(name="ask", description="Start an employee conversation as a task", guild=guild_ref)
    @app_commands.choices(employee=[app_commands.Choice(name=r.title(), value=r) for r in agents.ROLES])
    async def ask_command(interaction: discord.Interaction, employee: app_commands.Choice[str], message: str) -> None:
        if await owner_denied(interaction):
            return
        if not message.strip() or len(message) > 1500:
            await interaction.response.send_message("Conversation message must be 1–1500 characters.", ephemeral=True)
            return
        conn = agents.db()
        task_id = agents.enqueue(conn, employee.value, "Respond to the owner's conversation: " + message)
        conn.close()
        await interaction.response.send_message(f"{employee.name} received conversation task #{task_id}.", ephemeral=True)

    @tree.command(name="status", description="Show actual worker queue status", guild=guild_ref)
    async def status_command(interaction: discord.Interaction) -> None:
        if await owner_denied(interaction):
            return
        conn = agents.db()
        rows = agents.task_rows(conn)
        conn.close()
        counts = {state: sum(t["state"] == state for t in rows) for state in ("queued", "running", "done", "failed")}
        provider_ready = agents.gateway_runtime_available()
        await interaction.response.send_message("SQLite queue: " + ", ".join(f"{k} {v}" for k, v in counts.items())
                                                + (" · provider ready" if provider_ready
                                                   else " · waiting for provider; queued tasks are preserved")
                                                + (" · STOPPED" if (agents.STATE / "STOP").exists() else ""), ephemeral=True)

    @tree.command(name="stop", description="Emergency stop new worker inference", guild=guild_ref)
    async def stop_command(interaction: discord.Interaction) -> None:
        if await owner_denied(interaction):
            return
        (agents.STATE / "STOP").touch()
        await interaction.response.send_message("Emergency stop set. An in-flight provider request may finish.", ephemeral=True)

    @tree.command(name="resume", description="Resume worker processing", guild=guild_ref)
    async def resume_command(interaction: discord.Interaction) -> None:
        if await owner_denied(interaction):
            return
        (agents.STATE / "STOP").unlink(missing_ok=True)
        await interaction.response.send_message(
            "Worker resumed; queued work will run when an approved provider is available.", ephemeral=True)

    @tree.command(name="approvals", description="Review pending owner approvals", guild=guild_ref)
    async def approvals_command(interaction: discord.Interaction) -> None:
        if await owner_denied(interaction):
            return
        conn = agents.db()
        rows = conn.execute("SELECT id,task_id,kind,details,requested FROM approvals WHERE status='pending' ORDER BY id").fetchall()
        conn.close()
        if not rows:
            text = "No pending owner approvals."
        else:
            text = "\n".join(f"#{r['id']} task #{r['task_id']} · {r['kind']} · {r['details'][:500]}" for r in rows)
        await interaction.response.send_message(text[:1900], ephemeral=True)

    async def approval_decision(interaction: discord.Interaction, approval_id: int, approved: bool) -> None:
        if await owner_denied(interaction):
            return
        conn = agents.db()
        ok = agents.resolve_approval(conn, approval_id, approved, f"discord:{interaction.user.id}")
        conn.close()
        if not ok:
            await interaction.response.send_message("That approval is missing or already resolved.", ephemeral=True)
            return
        channel_id = channel_cache.get("approvals")
        channel = client.get_channel(channel_id) if channel_id else None
        if channel:
            await channel.send(f"Owner {'approved' if approved else 'rejected'} approval #{approval_id}. This records consent; the app currently has no external action executor.")
        await interaction.response.send_message(f"Approval #{approval_id} {'approved' if approved else 'rejected'}; no external action executed.", ephemeral=True)

    @tree.command(name="approve", description="Approve a pending owner action request", guild=guild_ref)
    async def approve_command(interaction: discord.Interaction, approval_id: int) -> None:
        await approval_decision(interaction, approval_id, True)

    @tree.command(name="reject", description="Reject a pending owner action request", guild=guild_ref)
    async def reject_command(interaction: discord.Interaction, approval_id: int) -> None:
        await approval_decision(interaction, approval_id, False)

    async def report_completed() -> None:
        await client.wait_until_ready()
        while not client.is_closed():
            conn = agents.db()
            rows = conn.execute("SELECT t.id,t.role,t.instruction,t.result FROM tasks t LEFT JOIN discord_deliveries d "
                                "ON d.task_id=t.id WHERE t.state='done' AND d.task_id IS NULL ORDER BY t.id").fetchall()
            conn.close()
            for row in rows:
                task_id = int(row["id"])
                channel_id = channel_cache.get(EMPLOYEE_CHANNEL[row["role"]])
                channel = client.get_channel(channel_id) if channel_id else None
                if channel:
                    embed = discord.Embed(title=f"{row['role'].title()} · task #{task_id}",
                                          description=(row["result"] or "")[:4000],
                                          color=0x4F7442, timestamp=datetime.now(timezone.utc))
                    embed.add_field(name="Assignment", value=(row["instruction"] or "")[:1000], inline=False)
                    await channel.send(embed=embed)
                    conn = agents.db()
                    conn.execute("INSERT OR IGNORE INTO discord_deliveries(task_id,sent_at) VALUES(?,?)",
                                 (task_id, agents.now()))
                    conn.commit()
                    conn.close()
            berlin_now = datetime.now(ZoneInfo("Europe/Berlin"))
            if berlin_now.hour >= 20:
                day = berlin_now.date().isoformat()
                conn = agents.db()
                sent = conn.execute("SELECT 1 FROM daily_reports WHERE report_day=?", (day,)).fetchone()
                if not sent:
                    rows = agents.task_rows(conn)
                    counts = {state: sum(t["state"] == state for t in rows)
                              for state in ("queued", "running", "done", "failed")}
                    channel_id = channel_cache.get("daily-reports")
                    channel = client.get_channel(channel_id) if channel_id else None
                    if channel:
                        await channel.send("**Workforce daily report · " + day + "**\n" +
                                           " · ".join(f"{k}: {v}" for k, v in counts.items()) +
                                           "\nGenerated from the local SQLite task queue.")
                        conn.execute("INSERT OR IGNORE INTO daily_reports(report_day,sent_at) VALUES(?,?)",
                                     (day, agents.now()))
                        conn.commit()
                conn.close()
            await asyncio.sleep(poll_seconds)

    @client.event
    async def on_ready() -> None:
        nonlocal report_task
        guild = client.get_guild(guild_id)
        if guild is None:
            raise RuntimeError("configured Discord server is not available to the bot")
        await ensure_server(guild)
        await tree.sync(guild=guild_ref)
        print(f"Discord connected to guild {guild_id}; owner verified; slash commands synced")
        if report_task is None or report_task.done():
            report_task = asyncio.create_task(report_completed(), name="workforce-reports")

    def worker_entry() -> None:
        try:
            agents.run_worker(5)
        except RuntimeError as error:
            print("Local worker not started: " + str(error))

    worker_thread = threading.Thread(target=worker_entry, name="workforce-worker", daemon=True)
    worker_thread.start()
    await client.start(token)


def main() -> int:
    try:
        asyncio.run(run_discord())
    except (RuntimeError, ValueError) as error:
        print("Discord not started: " + str(error))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
