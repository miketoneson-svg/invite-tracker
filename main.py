"""
Invite tracker bot (discord.py 2.x)

Tracks which invite link was used when someone joins, credits the inviter, and reports counts.

  /invites [user]   - see someone's invite count (joins, left, fake, bonus, total)
  /inviteleaderboard - top inviters
  /addinvites        - give or remove bonus invites (admin)
  /whoinvited         - see who invited a specific member

Setup
  1. pip install -U discord.py
  2. Discord Developer Portal -> Bot -> turn ON "Server Members Intent".
  3. Invite the bot with scopes  bot  and  applications.commands  and permissions:
     Manage Server (to read invites), View Channels, Send Messages, Embed Links.
  4. Set DISCORD_TOKEN and run:  python invite_tracker_bot.py
Railway: set CONFIG_PATH=/data/invites_data.json and add a Volume mounted at /data.
"""
import json
import os
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN")
DATA_FILE = Path(os.getenv("CONFIG_PATH") or Path(__file__).with_name("invites_data.json"))

intents = discord.Intents.default()
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

invite_cache: dict[int, dict[str, int]] = {}   # guild_id -> {invite_code: uses}
invite_owner: dict[int, dict[str, int]] = {}   # guild_id -> {invite_code: inviter_id}


# ---------- storage ----------
def load() -> dict:
    try:
        return json.loads(DATA_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save(d: dict) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(d, indent=2))


def gdata(guild_id: int) -> dict:
    d = load()
    g = d.setdefault(str(guild_id), {"members": {}})  # uid -> {regular, left, fake, bonus, invited_by}
    return d, g


def member_row(g: dict, uid: int) -> dict:
    return g["members"].setdefault(str(uid), {"regular": 0, "left": 0, "fake": 0, "bonus": 0, "invited_by": None})


def total(row: dict) -> int:
    return row["regular"] + row["bonus"] - row["left"] - row["fake"]


async def snapshot(guild: discord.Guild):
    try:
        invites = await guild.invites()
    except discord.Forbidden:
        return
    invite_cache[guild.id] = {inv.code: inv.uses or 0 for inv in invites}
    invite_owner[guild.id] = {inv.code: inv.inviter.id for inv in invites if inv.inviter}
    try:
        vanity = await guild.vanity_invite()
        if vanity:
            invite_cache[guild.id][vanity.code] = vanity.uses or 0
    except (discord.Forbidden, discord.HTTPException):
        pass


# ---------- events ----------
@bot.event
async def setup_hook():
    await bot.tree.sync()


@bot.event
async def on_ready():
    for guild in bot.guilds:
        await snapshot(guild)
    print(f"Logged in as {bot.user}, tracking invites in {len(bot.guilds)} server(s)")


@bot.event
async def on_guild_join(guild: discord.Guild):
    await snapshot(guild)


@bot.event
async def on_invite_create(invite: discord.Invite):
    invite_cache.setdefault(invite.guild.id, {})[invite.code] = invite.uses or 0
    if invite.inviter:
        invite_owner.setdefault(invite.guild.id, {})[invite.code] = invite.inviter.id


@bot.event
async def on_invite_delete(invite: discord.Invite):
    invite_cache.get(invite.guild.id, {}).pop(invite.code, None)
    invite_owner.get(invite.guild.id, {}).pop(invite.code, None)


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    before = dict(invite_cache.get(guild.id, {}))
    await snapshot(guild)
    after = invite_cache.get(guild.id, {})

    used_code, inviter_id = None, None
    for code, uses in after.items():
        if uses > before.get(code, 0):
            used_code = code
            inviter_id = invite_owner.get(guild.id, {}).get(code)
            break

    fake = member.account_age_days < 3 if hasattr(member, "account_age_days") else \
        (discord.utils.utcnow() - member.created_at).days < 3

    d, g = gdata(guild.id)
    joined_row = member_row(g, member.id)
    joined_row["invited_by"] = inviter_id
    if inviter_id:
        inv_row = member_row(g, inviter_id)
        if fake:
            inv_row["fake"] += 1
        else:
            inv_row["regular"] += 1
    save(d)

    if inviter_id:
        inviter = guild.get_member(inviter_id)
        name = inviter.mention if inviter else f"<@{inviter_id}>"
        tag = " (new account, flagged as fake)" if fake else ""
        text = f"{member.mention} joined — invited by {name}{tag}. They now have **{total(member_row(g, inviter_id))}** invites."
    else:
        text = f"{member.mention} joined, but I couldn't tell which invite was used (it may have been deleted, or they used the vanity URL)."
    channel = guild.system_channel
    if channel:
        try:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            pass


@bot.event
async def on_member_remove(member: discord.Member):
    d, g = gdata(member.guild.id)
    row = member_row(g, member.id)
    inviter_id = row.get("invited_by")
    if inviter_id:
        member_row(g, inviter_id)["left"] += 1
        save(d)


@bot.tree.error
async def on_app_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    msg = "You don't have permission to do that." if isinstance(error, app_commands.MissingPermissions) \
        else f"Something went wrong: {error}"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ---------- commands ----------
@bot.tree.command(name="invites", description="See someone's invite count")
@app_commands.guild_only()
@app_commands.describe(user="Whose invites to check (blank = you)")
async def invites_cmd(interaction: discord.Interaction, user: Optional[discord.Member] = None):
    user = user or interaction.user
    _, g = gdata(interaction.guild_id)
    row = member_row(g, user.id)
    embed = discord.Embed(title=f"{user.display_name}'s invites", color=discord.Color.blurple())
    embed.add_field(name="Total", value=str(total(row)), inline=True)
    embed.add_field(name="Regular", value=str(row["regular"]), inline=True)
    embed.add_field(name="Bonus", value=str(row["bonus"]), inline=True)
    embed.add_field(name="Left", value=str(row["left"]), inline=True)
    embed.add_field(name="Fake / flagged", value=str(row["fake"]), inline=True)
    embed.set_thumbnail(url=user.display_avatar.url)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="inviteleaderboard", description="Top inviters in this server")
@app_commands.guild_only()
async def inviteleaderboard(interaction: discord.Interaction):
    _, g = gdata(interaction.guild_id)
    rows = sorted(g["members"].items(), key=lambda kv: total(kv[1]), reverse=True)
    rows = [(uid, row) for uid, row in rows if total(row) != 0][:10]
    if not rows:
        return await interaction.response.send_message("No invites tracked yet.")
    embed = discord.Embed(title="Invite leaderboard", color=discord.Color.gold())
    lines = []
    for i, (uid, row) in enumerate(rows, 1):
        member = interaction.guild.get_member(int(uid))
        name = member.display_name if member else f"ID:{uid}"
        lines.append(f"**{i}.** {name} — {total(row)} invites")
    embed.description = "\n".join(lines)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="whoinvited", description="See who invited a specific member")
@app_commands.guild_only()
@app_commands.describe(member="The member to check")
async def whoinvited(interaction: discord.Interaction, member: discord.Member):
    _, g = gdata(interaction.guild_id)
    inviter_id = member_row(g, member.id).get("invited_by")
    if not inviter_id:
        return await interaction.response.send_message(f"I don't have an invite record for {member.mention}.")
    inviter = interaction.guild.get_member(inviter_id)
    name = inviter.mention if inviter else f"<@{inviter_id}>"
    await interaction.response.send_message(f"{member.mention} was invited by {name}.")


@bot.tree.command(name="addinvites", description="Give or remove bonus invites for a member")
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(member="Who to adjust", amount="Positive to add, negative to remove")
async def addinvites(interaction: discord.Interaction, member: discord.Member, amount: int):
    d, g = gdata(interaction.guild_id)
    row = member_row(g, member.id)
    row["bonus"] += amount
    save(d)
    await interaction.response.send_message(
        f"{'Added' if amount >= 0 else 'Removed'} **{abs(amount)}** bonus invite(s) for {member.mention}. "
        f"They now have **{total(row)}** total.", ephemeral=True)


@bot.tree.command(name="invitesync", description="Re-scan this server's invites (fixes drift after an outage)")
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_guild=True)
async def invitesync(interaction: discord.Interaction):
    await snapshot(interaction.guild)
    await interaction.response.send_message("Invite cache refreshed.", ephemeral=True)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Set the DISCORD_TOKEN environment variable first.")
    bot.run(TOKEN)
