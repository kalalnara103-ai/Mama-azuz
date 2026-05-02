import discord
from discord import app_commands
from discord.ext import commands, tasks
import json
import os
import io
import asyncio
import aiohttp
from datetime import datetime, time
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# ── Config ──────────────────────────────────────────────────────────────────

TOKEN        = os.environ.get("DISCORD_BOT_TOKEN", "")
DATA_DIR     = os.environ.get("DATA_DIR", "./data")
TEAMS_FILE   = os.path.join(DATA_DIR, "teams.json")
CONFIG_FILE  = os.path.join(DATA_DIR, "config.json")
PREFIX       = "-"
MANAGER_ROLE = "مسؤول قروبات"

os.makedirs(DATA_DIR, exist_ok=True)

# ── Data helpers ─────────────────────────────────────────────────────────────

def _load(path):
    try:
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def get_team(guild_id: str, team_name: str):
    data = _load(TEAMS_FILE)
    return data.get(guild_id, {}).get(team_name)

def upsert_team(guild_id: str, team_name: str, **kwargs):
    data = _load(TEAMS_FILE)
    if guild_id not in data:
        data[guild_id] = {}
    existing = data[guild_id].get(team_name, {
        "points": 0, "activity": 0, "roleColor": "#5865F2"
    })
    existing.update(kwargs)
    data[guild_id][team_name] = existing
    _save(TEAMS_FILE, data)

def add_points(guild_id: str, team_name: str, pts: int):
    data = _load(TEAMS_FILE)
    team = data.get(guild_id, {}).get(team_name)
    if not team:
        return None
    team["points"] = max(0, team.get("points", 0) + pts)
    _save(TEAMS_FILE, data)
    return team

def increment_activity(guild_id: str, team_name: str):
    data = _load(TEAMS_FILE)
    team = data.get(guild_id, {}).get(team_name)
    if team:
        team["activity"] = team.get("activity", 0) + 1
        _save(TEAMS_FILE, data)

def get_top_teams(guild_id: str, limit=5):
    data = _load(TEAMS_FILE)
    teams = list(data.get(guild_id, {}).values())
    teams.sort(key=lambda t: (t.get("points", 0), t.get("activity", 0)), reverse=True)
    return teams[:limit]

def delete_team_data(guild_id: str, team_name: str):
    data = _load(TEAMS_FILE)
    if guild_id in data and team_name in data[guild_id]:
        del data[guild_id][team_name]
        _save(TEAMS_FILE, data)

def get_guild_config(guild_id: str):
    return _load(CONFIG_FILE).get(guild_id, {})

def set_guild_config(guild_id: str, **kwargs):
    data = _load(CONFIG_FILE)
    if guild_id not in data:
        data[guild_id] = {}
    data[guild_id].update(kwargs)
    _save(CONFIG_FILE, data)

def all_guild_ids():
    return list(_load(CONFIG_FILE).keys())

# ── Permission helpers ────────────────────────────────────────────────────────

def is_owner_or_manager(member: discord.Member, team_name: str) -> bool:
    if member.guild_permissions.administrator:
        return True
    names = {r.name for r in member.roles}
    return MANAGER_ROLE in names or f"راعي | {team_name}" in names

def can_manage_team(member: discord.Member, team_name: str) -> bool:
    if member.guild_permissions.administrator:
        return True
    names = {r.name for r in member.roles}
    return (MANAGER_ROLE in names or
            f"راعي | {team_name}" in names or
            f"نائب | {team_name}" in names or
            f"مسؤول | {team_name}" in names)

def is_global_manager(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    return any(r.name == MANAGER_ROLE for r in member.roles)

# ── Image generation ──────────────────────────────────────────────────────────

RANK_COLORS = [
    {"main": (255, 215, 0),   "sub": (255, 165, 0),  "glow": (255, 215, 0, 80)},
    {"main": (192, 192, 192), "sub": (168, 168, 168), "glow": (192, 192, 192, 80)},
    {"main": (205, 127, 50),  "sub": (160, 82, 45),   "glow": (205, 127, 50, 80)},
    {"main": (88, 101, 242),  "sub": (71, 82, 196),   "glow": (88, 101, 242, 60)},
    {"main": (87, 242, 135),  "sub": (59, 165, 92),   "glow": (87, 242, 135, 60)},
]

def hex_to_rgb(hex_color: str):
    hex_color = hex_color.lstrip("#")
    if len(hex_color) != 6:
        return (88, 101, 242)
    return tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))

def draw_rounded_rect(draw, xy, radius, fill=None, outline=None, width=1):
    x1, y1, x2, y2 = xy
    draw.rounded_rectangle([x1, y1, x2, y2], radius=radius, fill=fill, outline=outline, width=width)

async def fetch_image(url: str, size: tuple) -> Image.Image | None:
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=5)) as r:
                if r.status == 200:
                    data = await r.read()
                    img = Image.open(io.BytesIO(data)).convert("RGBA").resize(size, Image.LANCZOS)
                    return img
    except Exception:
        pass
    return None

def circle_crop(img: Image.Image) -> Image.Image:
    size = img.size
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size[0]-1, size[1]-1), fill=255)
    result = Image.new("RGBA", size, (0, 0, 0, 0))
    result.paste(img, mask=mask)
    return result

async def generate_top_teams_image(teams: list, guild_name: str, guild_icon_url: str = None) -> bytes:
    W = 900
    CARD_H = 110
    PAD = 28
    HEADER_H = 120
    H = HEADER_H + len(teams) * (CARD_H + 16) + PAD * 2

    img = Image.new("RGBA", (W, H), (13, 17, 23, 255))
    draw = ImageDraw.Draw(img)

    # Grid pattern
    for gx in range(0, W, 40):
        draw.line([(gx, 0), (gx, H)], fill=(255, 255, 255, 6), width=1)
    for gy in range(0, H, 40):
        draw.line([(0, gy), (W, gy)], fill=(255, 255, 255, 6), width=1)

    # Guild icon
    if guild_icon_url:
        gicon = await fetch_image(guild_icon_url, (72, 72))
        if gicon:
            gicon = circle_crop(gicon)
            img.paste(gicon, (24, 24), gicon)
            draw.ellipse([22, 22, 96, 96], outline=(88, 101, 242), width=3)

    # Title
    try:
        font_big   = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
        font_med   = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
        font_name  = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 14)
        font_pts   = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
        font_rank  = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 20)
    except Exception:
        font_big = font_med = font_name = font_small = font_pts = font_rank = ImageFont.load_default()

    title = "TOP TEAMS"
    bbox = draw.textbbox((0, 0), title, font=font_big)
    tw = bbox[2] - bbox[0]
    draw.text(((W - tw) // 2, 18), title, fill=(255, 255, 255), font=font_big)

    # Subtitle
    bbox2 = draw.textbbox((0, 0), guild_name, font=font_med)
    sw = bbox2[2] - bbox2[0]
    draw.text(((W - sw) // 2, 64), guild_name, fill=(139, 148, 158), font=font_med)

    # Divider
    draw.line([(PAD, HEADER_H - 8), (W - PAD, HEADER_H - 8)], fill=(88, 101, 242), width=2)

    max_points = max((t.get("points", 0) for t in teams), default=1) or 1

    for i, team in enumerate(teams):
        rank = RANK_COLORS[i] if i < len(RANK_COLORS) else RANK_COLORS[-1]
        cy = HEADER_H + PAD + i * (CARD_H + 16)
        cx = PAD
        cw = W - PAD * 2

        # Card background
        card_layer = Image.new("RGBA", (cw, CARD_H), (0, 0, 0, 0))
        cd = ImageDraw.Draw(card_layer)
        draw_rounded_rect(cd, [0, 0, cw, CARD_H], radius=18,
                          fill=(255, 255, 255, 18),
                          outline=(*rank["main"], 140) if i < 3 else (255, 255, 255, 20),
                          width=2 if i == 0 else 1)
        img.paste(card_layer, (cx, cy), card_layer)
        draw = ImageDraw.Draw(img)

        # Rank badge
        badge_x = cx + 34
        badge_y = cy + CARD_H // 2
        badge_r = 22
        if i < 3:
            draw.ellipse([badge_x - badge_r, badge_y - badge_r,
                          badge_x + badge_r, badge_y + badge_r],
                         fill=rank["main"])
            num = str(i + 1)
            nb = draw.textbbox((0, 0), num, font=font_rank)
            nw, nh = nb[2] - nb[0], nb[3] - nb[1]
            draw.text((badge_x - nw // 2, badge_y - nh // 2 - 2), num,
                      fill=(0, 0, 0), font=font_rank)
        else:
            draw.text((badge_x - 10, badge_y - 12), f"#{i+1}",
                      fill=(139, 148, 158), font=font_rank)

        # Team icon circle
        icon_size = 68
        icon_x = cx + 68
        icon_y = cy + (CARD_H - icon_size) // 2
        icon_cx = icon_x + icon_size // 2
        icon_cy = icon_y + icon_size // 2

        team_icon = None
        if team.get("iconUrl"):
            team_icon = await fetch_image(team["iconUrl"], (icon_size, icon_size))
        if team_icon:
            team_icon = circle_crop(team_icon)
            img.paste(team_icon, (icon_x, icon_y), team_icon)
        else:
            role_color = hex_to_rgb(team.get("roleColor", "#5865F2"))
            circ = Image.new("RGBA", (icon_size, icon_size), (0, 0, 0, 0))
            cd2 = ImageDraw.Draw(circ)
            cd2.ellipse([0, 0, icon_size - 1, icon_size - 1], fill=(*role_color, 220))
            img.paste(circ, (icon_x, icon_y), circ)

        # Icon ring (top 3)
        if i < 3:
            draw.ellipse([icon_x - 3, icon_y - 3,
                          icon_x + icon_size + 3, icon_y + icon_size + 3],
                         outline=rank["main"], width=2)

        # Team name
        name_color = rank["main"] if i < 3 else (230, 237, 243)
        team_name = team.get("teamName", "Unknown")
        draw.text((icon_x + icon_size + 16, cy + 28), team_name,
                  fill=name_color, font=font_name)

        # Activity
        activity_str = f"{team.get('activity', 0):,} تفاعل"
        draw.text((icon_x + icon_size + 16, cy + 58), "⚡ " + activity_str,
                  fill=(87, 242, 135), font=font_small)

        # Points (right side)
        pts_str = f"{team.get('points', 0):,}"
        pts_bbox = draw.textbbox((0, 0), pts_str, font=font_pts)
        pts_w = pts_bbox[2] - pts_bbox[0]
        pts_color = rank["main"] if i == 0 else (230, 237, 243)
        draw.text((cx + cw - pts_w - 20, cy + 28), pts_str,
                  fill=pts_color, font=font_pts)

        label_bbox = draw.textbbox((0, 0), "نقطة", font=font_small)
        lw = label_bbox[2] - label_bbox[0]
        draw.text((cx + cw - lw - 20, cy + 66), "نقطة",
                  fill=(139, 148, 158), font=font_small)

        # Progress bar
        bar_x = icon_x + icon_size + 16
        bar_y = cy + 84
        bar_w = (cx + cw - 200) - bar_x
        bar_h = 6
        progress = min(team.get("points", 0) / max_points, 1.0)

        draw.rounded_rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + bar_h],
                                radius=3, fill=(255, 255, 255, 20))
        if progress > 0:
            fill_w = max(int(bar_w * progress), 8)
            draw.rounded_rectangle([bar_x, bar_y, bar_x + fill_w, bar_y + bar_h],
                                    radius=3, fill=rank["main"])

    # Footer
    footer = f"Team Manager Bot  •  {datetime.now().strftime('%Y-%m-%d')}"
    fb = draw.textbbox((0, 0), footer, font=font_small)
    fw = fb[2] - fb[0]
    draw.text(((W - fw) // 2, H - 18), footer, fill=(48, 54, 61), font=font_small)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()

# ── Bot setup ─────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix=PREFIX, intents=intents)

# ── Daily scheduler ───────────────────────────────────────────────────────────

@tasks.loop(time=time(hour=0, minute=0))
async def daily_top5():
    print("Running daily top-5 update")
    for guild_id in all_guild_ids():
        config = get_guild_config(guild_id)
        if not config.get("top5ChannelId"):
            continue
        guild = bot.get_guild(int(guild_id))
        if not guild:
            continue
        try:
            await guild.chunk()
            for role in guild.roles:
                if role.name.startswith("تيم | "):
                    tn = role.name.replace("تيم | ", "")
                    if not get_team(guild_id, tn):
                        upsert_team(guild_id, tn, teamName=tn, roleColor=str(role.color))
            top = get_top_teams(guild_id, 5)
            if not top:
                continue
            channel = guild.get_channel(int(config["top5ChannelId"]))
            if not channel:
                continue
            icon_url = guild.icon.url if guild.icon else None
            img_bytes = await generate_top_teams_image(top, guild.name, icon_url)
            await channel.send(
                content="@everyone 🏆 **تحديث يومي | أفضل 5 تيمات**",
                file=discord.File(io.BytesIO(img_bytes), filename="top-teams.png")
            )
        except Exception as e:
            print(f"Daily top-5 error for {guild_id}: {e}")

# ── Bot events ────────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    print(f"Bot ready: {bot.user}")
    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} slash commands globally")
    except Exception as e:
        print(f"Sync error: {e}")
    daily_top5.start()

@bot.event
async def on_guild_join(guild):
    try:
        await bot.tree.sync(guild=guild)
    except Exception as e:
        print(f"Guild join sync error: {e}")

@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return
    # Track activity
    guild_id = str(message.guild.id)
    for role in message.author.roles:
        if role.name.startswith("تيم | "):
            team_name = role.name.replace("تيم | ", "")
            if not get_team(guild_id, team_name):
                upsert_team(guild_id, team_name, teamName=team_name, roleColor=str(role.color))
            increment_activity(guild_id, team_name)
            break
    await bot.process_commands(message)

# ═══════════════════════════════════════════════════════════════════════════════
# SLASH COMMANDS
# ═══════════════════════════════════════════════════════════════════════════════

# ── /create-team ─────────────────────────────────────────────────────────────

@bot.tree.command(name="create-team", description="إنشاء تيم جديد داخل السيرفر")
@app_commands.describe(
    name="اسم التيم",
    color="لون الرول (مثال: #FF5733)",
    description="وصف التيم",
    owner="راعي القروب (المالك)"
)
@app_commands.default_permissions(manage_roles=True)
async def create_team(interaction: discord.Interaction, name: str,
                      color: str = "#5865F2", description: str = "",
                      owner: discord.Member = None):
    await interaction.response.defer()
    guild = interaction.guild
    guild_id = str(guild.id)
    owner = owner or interaction.user

    if discord.utils.get(guild.roles, name=f"تيم | {name}"):
        return await interaction.followup.send(f"❌ يوجد تيم باسم **{name}** مسبقاً!")

    try:
        disc_color = discord.Color(int(color.lstrip("#"), 16))
    except Exception:
        disc_color = discord.Color(0x5865F2)

    safe = name.replace(" ", "-").lower()

    member_role = await guild.create_role(name=f"تيم | {name}",   color=disc_color, mentionable=True)
    mod_role    = await guild.create_role(name=f"مسؤول | {name}", color=disc_color, mentionable=True,
                                          permissions=discord.Permissions(manage_messages=True, mute_members=True))
    vice_role   = await guild.create_role(name=f"نائب | {name}",  color=disc_color, mentionable=True,
                                          permissions=discord.Permissions(manage_messages=True, mute_members=True))
    owner_role  = await guild.create_role(name=f"راعي | {name}",  color=disc_color, hoist=True, mentionable=True,
                                          permissions=discord.Permissions(manage_messages=True, mute_members=True, move_members=True))

    ow_deny  = discord.PermissionOverwrite(view_channel=False)
    ow_mem   = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
    ow_mod   = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_messages=True, mute_members=True)
    ow_vice  = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_messages=True, mute_members=True, move_members=True)
    ow_owner = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_messages=True, mute_members=True, move_members=True, manage_channels=True)

    cat_overwrites = {
        guild.default_role: ow_deny,
        member_role: ow_mem,
        mod_role:    ow_mod,
        vice_role:   ow_vice,
        owner_role:  ow_owner,
    }

    ann_overwrites = {
        guild.default_role: ow_deny,
        member_role: discord.PermissionOverwrite(view_channel=True, read_message_history=True, send_messages=False),
        mod_role:    ow_mod,
        vice_role:   ow_vice,
        owner_role:  ow_owner,
    }

    category = await guild.create_category(f"🏆 تيم {name}", overwrites=cat_overwrites)
    text_ch  = await guild.create_text_channel(f"💬│{safe}-شات",     category=category, topic=description or f"دردشة تيم {name}")
    ann_ch   = await guild.create_text_channel(f"📢│{safe}-إعلانات", category=category, overwrites=ann_overwrites)
    await guild.create_voice_channel(f"🔊 {name}", category=category)

    owner_member = guild.get_member(owner.id) if isinstance(owner, discord.User) else owner
    if owner_member:
        await owner_member.add_roles(member_role, vice_role, owner_role)

    upsert_team(guild_id, name, teamName=name, points=0, activity=0,
                roleColor=color, ownerId=str(owner.id))

    await interaction.followup.send(
        f"✅ **تم إنشاء تيم {name} بنجاح!**\n\n"
        f"👑 **الرولات:**\n"
        f"• راعي القروب: {owner_role.mention}\n"
        f"• نائب القروب: {vice_role.mention}\n"
        f"• مسؤول القروب: {mod_role.mention}\n"
        f"• عضو: {member_role.mention}\n\n"
        f"📁 **القنوات:** {text_ch.mention} | {ann_ch.mention}\n"
        f"👤 **الراعي:** {owner.mention}"
        + (f"\n📝 {description}" if description else "")
    )

# ── /delete-team ──────────────────────────────────────────────────────────────

@bot.tree.command(name="delete-team", description="حذف تيم مع جميع قنواته ورولاته")
@app_commands.describe(name="اسم التيم")
@app_commands.default_permissions(manage_roles=True)
async def delete_team(interaction: discord.Interaction, name: str):
    await interaction.response.defer()
    guild = interaction.guild
    prefixes = ["تيم", "راعي", "نائب", "مسؤول", "قائد"]
    roles = [r for p in prefixes for r in guild.roles if r.name == f"{p} | {name}"]
    if not roles:
        return await interaction.followup.send(f"❌ لم يتم إيجاد تيم باسم **{name}**!")
    cat = discord.utils.get(guild.categories, name=f"🏆 تيم {name}")
    deleted_ch = 0
    if cat:
        for ch in cat.channels:
            await ch.delete()
            deleted_ch += 1
        await cat.delete()
    for role in roles:
        await role.delete()
    delete_team_data(str(guild.id), name)
    await interaction.followup.send(f"🗑️ **تم حذف تيم {name}!**\n• {deleted_ch} قناة\n• {len(roles)} رول")

# ── /add-member ───────────────────────────────────────────────────────────────

@bot.tree.command(name="add-member", description="إضافة عضو إلى تيم")
@app_commands.describe(team="اسم التيم", user="العضو")
@app_commands.default_permissions(manage_roles=True)
async def add_member(interaction: discord.Interaction, team: str, user: discord.Member):
    await interaction.response.defer()
    role = discord.utils.get(interaction.guild.roles, name=f"تيم | {team}")
    if not role:
        return await interaction.followup.send(f"❌ لم يتم إيجاد تيم باسم **{team}**!")
    if role in user.roles:
        return await interaction.followup.send(f"⚠️ {user.mention} موجود في **{team}** بالفعل!")
    await user.add_roles(role)
    await interaction.followup.send(f"✅ {user.mention} انضم إلى تيم **{team}** 🎉")

# ── /remove-member ────────────────────────────────────────────────────────────

@bot.tree.command(name="remove-member", description="إزالة عضو من تيم")
@app_commands.describe(team="اسم التيم", user="العضو")
@app_commands.default_permissions(manage_roles=True)
async def remove_member(interaction: discord.Interaction, team: str, user: discord.Member):
    await interaction.response.defer()
    prefixes = ["تيم", "راعي", "نائب", "مسؤول", "قائد"]
    roles = [r for p in prefixes for r in user.roles if r.name == f"{p} | {team}"]
    if not roles:
        return await interaction.followup.send(f"⚠️ {user.mention} ليس في **{team}**!")
    await user.remove_roles(*roles)
    await interaction.followup.send(f"✅ تم إزالة {user.mention} من تيم **{team}**")

# ── /set-vice ─────────────────────────────────────────────────────────────────

@bot.tree.command(name="set-vice", description="تعيين نائب القروب — لراعي القروب فقط")
@app_commands.describe(team="اسم التيم", user="العضو")
async def set_vice(interaction: discord.Interaction, team: str, user: discord.Member):
    await interaction.response.defer()
    guild = interaction.guild
    invoker = guild.get_member(interaction.user.id)
    is_owner = any(r.name == f"راعي | {team}" for r in invoker.roles)
    if not is_owner and not is_global_manager(invoker):
        return await interaction.followup.send("❌ فقط **راعي القروب** أو **مسؤول قروبات** يمكنهم تعيين النائب.")
    team_role = discord.utils.get(guild.roles, name=f"تيم | {team}")
    vice_role = discord.utils.get(guild.roles, name=f"نائب | {team}")
    if not team_role or not vice_role:
        return await interaction.followup.send(f"❌ ما وجدت تيم باسم **{team}**!")
    # Remove old vice
    old_vices = [m for m in guild.members if vice_role in m.roles]
    for m in old_vices:
        await m.remove_roles(vice_role)
    if team_role not in user.roles:
        await user.add_roles(team_role)
    await user.add_roles(vice_role)
    await interaction.followup.send(f"✅ {user.mention} أصبح **نائب القروب** لتيم **{team}** 🥈")

# ── /set-group-mod ────────────────────────────────────────────────────────────

@bot.tree.command(name="set-group-mod", description="تعيين مسؤول القروب لكل قروب")
@app_commands.describe(team="اسم التيم", user="العضو")
async def set_group_mod(interaction: discord.Interaction, team: str, user: discord.Member):
    await interaction.response.defer()
    invoker = interaction.guild.get_member(interaction.user.id)
    if not can_manage_team(invoker, team):
        return await interaction.followup.send("❌ فقط **راعي القروب** أو **نائبه** يمكنهم تعيين مسؤول القروب.")
    guild = interaction.guild
    team_role = discord.utils.get(guild.roles, name=f"تيم | {team}")
    mod_role  = discord.utils.get(guild.roles, name=f"مسؤول | {team}")
    if not team_role or not mod_role:
        return await interaction.followup.send(f"❌ ما وجدت تيم باسم **{team}**!")
    if team_role not in user.roles:
        await user.add_roles(team_role)
    await user.add_roles(mod_role)
    await interaction.followup.send(f"✅ {user.mention} أصبح **مسؤول القروب** لتيم **{team}** 🛡️")

# ── /set-leader ───────────────────────────────────────────────────────────────

@bot.tree.command(name="set-leader", description="تعيين قائد لتيم")
@app_commands.describe(team="اسم التيم", user="العضو")
@app_commands.default_permissions(manage_roles=True)
async def set_leader(interaction: discord.Interaction, team: str, user: discord.Member):
    await interaction.response.defer()
    guild = interaction.guild
    team_role   = discord.utils.get(guild.roles, name=f"تيم | {team}")
    leader_role = discord.utils.get(guild.roles, name=f"قائد | {team}")
    if not team_role:
        return await interaction.followup.send(f"❌ ما وجدت تيم باسم **{team}**!")
    if leader_role is None:
        try:
            disc_color = team_role.color
        except Exception:
            disc_color = discord.Color(0x5865F2)
        leader_role = await guild.create_role(name=f"قائد | {team}", color=disc_color, mentionable=True)
    for m in guild.members:
        if leader_role in m.roles:
            await m.remove_roles(leader_role)
    if team_role not in user.roles:
        await user.add_roles(team_role)
    await user.add_roles(leader_role)
    await interaction.followup.send(f"✅ {user.mention} أصبح **قائد** تيم **{team}** 👑")

# ── /list-teams ───────────────────────────────────────────────────────────────

@bot.tree.command(name="list-teams", description="عرض جميع التيمات في السيرفر")
async def list_teams(interaction: discord.Interaction):
    await interaction.response.defer()
    guild = interaction.guild
    await guild.chunk()
    team_roles = [r for r in guild.roles if r.name.startswith("تيم | ")]
    if not team_roles:
        return await interaction.followup.send("📋 لا يوجد أي تيم.\nاستخدم `/create-team` لإنشاء تيم.")
    lines = [f"**📋 التيمات ({len(team_roles)})**\n"]
    for role in team_roles:
        tn = role.name.replace("تيم | ", "")
        members = [m for m in guild.members if role in m.roles]
        owner_role = discord.utils.get(guild.roles, name=f"راعي | {tn}")
        owners = [m for m in guild.members if owner_role and owner_role in m.roles] if owner_role else []
        owner_str = owners[0].mention if owners else "لا يوجد"
        lines.append(f"**{tn}** — 👥 {len(members)} عضو | 👑 {owner_str}")
    await interaction.followup.send("\n".join(lines))

# ── /team-info ────────────────────────────────────────────────────────────────

@bot.tree.command(name="team-info", description="معلومات تفصيلية عن تيم")
@app_commands.describe(name="اسم التيم")
async def team_info(interaction: discord.Interaction, name: str):
    await interaction.response.defer()
    guild = interaction.guild
    await guild.chunk()
    role = discord.utils.get(guild.roles, name=f"تيم | {name}")
    if not role:
        return await interaction.followup.send(f"❌ ما وجدت تيم باسم **{name}**!")
    members = [m for m in guild.members if role in m.roles]
    owner_role = discord.utils.get(guild.roles, name=f"راعي | {name}")
    vice_role  = discord.utils.get(guild.roles, name=f"نائب | {name}")
    mod_role   = discord.utils.get(guild.roles, name=f"مسؤول | {name}")
    owners  = [m for m in guild.members if owner_role and owner_role in m.roles]
    vices   = [m for m in guild.members if vice_role  and vice_role  in m.roles]
    mods    = [m for m in guild.members if mod_role   and mod_role   in m.roles]
    cat = discord.utils.get(guild.categories, name=f"🏆 تيم {name}")
    channels = cat.channels if cat else []
    data = get_team(str(guild.id), name)
    msg = (
        f"**🏆 تيم {name}**\n\n"
        f"👑 **الراعي:** {owners[0].mention if owners else 'لا يوجد'}\n"
        f"🥈 **النائب:** {', '.join(m.mention for m in vices) or 'لا يوجد'}\n"
        f"🛡️ **المسؤول:** {', '.join(m.mention for m in mods) or 'لا يوجد'}\n"
        f"👥 **الأعضاء:** {len(members)}\n"
        f"⭐ **النقاط:** {data.get('points', 0) if data else 0:,}\n"
        f"⚡ **التفاعلات:** {data.get('activity', 0) if data else 0:,}\n"
        f"📁 **القنوات:** {', '.join(c.mention for c in channels) or 'لا يوجد'}"
    )
    await interaction.followup.send(msg)

# ── /top-teams ────────────────────────────────────────────────────────────────

@bot.tree.command(name="top-teams", description="أفضل 5 تيمات في السيرفر")
async def top_teams(interaction: discord.Interaction):
    await interaction.response.defer()
    guild = interaction.guild
    guild_id = str(guild.id)
    await guild.chunk()
    for role in guild.roles:
        if role.name.startswith("تيم | "):
            tn = role.name.replace("تيم | ", "")
            if not get_team(guild_id, tn):
                upsert_team(guild_id, tn, teamName=tn, roleColor=str(role.color))
    top = get_top_teams(guild_id, 5)
    if not top:
        return await interaction.followup.send("📋 لا يوجد أي تيم حتى الآن.")
    icon_url = guild.icon.url if guild.icon else None
    img_bytes = await generate_top_teams_image(top, guild.name, icon_url)
    await interaction.followup.send(file=discord.File(io.BytesIO(img_bytes), filename="top-teams.png"))

# ── /points ───────────────────────────────────────────────────────────────────

@bot.tree.command(name="points", description="إدارة نقاط التيمات")
@app_commands.describe(action="add أو remove أو reset", team="اسم التيم", amount="عدد النقاط", reason="السبب")
async def points_cmd(interaction: discord.Interaction,
                     action: str, team: str,
                     amount: int = 0, reason: str = ""):
    await interaction.response.defer()
    guild = interaction.guild
    invoker = guild.get_member(interaction.user.id)
    if not is_global_manager(invoker):
        return await interaction.followup.send("❌ فقط **مسؤول قروبات** يمكنه إدارة النقاط.")
    guild_id = str(guild.id)
    team_role = discord.utils.get(guild.roles, name=f"تيم | {team}")
    if not team_role:
        return await interaction.followup.send(f"❌ ما وجدت تيم باسم **{team}**!")
    if not get_team(guild_id, team):
        upsert_team(guild_id, team, teamName=team, points=0, activity=0, roleColor=str(team_role.color))
    if action == "reset":
        upsert_team(guild_id, team, points=0, activity=0)
        return await interaction.followup.send(f"🔄 تم تصفير نقاط تيم **{team}**.")
    pts = amount if action == "add" else -amount
    updated = add_points(guild_id, team, pts)
    emoji = "⬆️" if action == "add" else "⬇️"
    await interaction.followup.send(
        f"{emoji} **{team}**: `{updated.get('points',0) - pts}` ← `{updated.get('points',0)}`\n"
        + (f"📝 {reason}" if reason else "")
    )

# ── /group-manager ────────────────────────────────────────────────────────────

@bot.tree.command(name="group-manager", description="إدارة رول مسؤول قروبات")
@app_commands.describe(action="setup أو assign أو remove أو list", user="العضو (للـ assign/remove)")
@app_commands.default_permissions(administrator=True)
async def group_manager(interaction: discord.Interaction, action: str, user: discord.Member = None):
    await interaction.response.defer()
    guild = interaction.guild

    if action == "setup":
        if discord.utils.get(guild.roles, name=MANAGER_ROLE):
            return await interaction.followup.send(f"⚠️ رول **{MANAGER_ROLE}** موجود بالفعل!")
        role = await guild.create_role(
            name=MANAGER_ROLE, color=discord.Color(0xE74C3C),
            hoist=True, mentionable=True,
            permissions=discord.Permissions(manage_roles=True, manage_channels=True,
                                            manage_messages=True, mute_members=True, move_members=True)
        )
        return await interaction.followup.send(f"✅ تم إنشاء رول **{MANAGER_ROLE}**: {role.mention}")

    role = discord.utils.get(guild.roles, name=MANAGER_ROLE)
    if not role:
        return await interaction.followup.send(f"❌ رول **{MANAGER_ROLE}** غير موجود!\nاستخدم `action: setup` أولاً.")

    if action == "assign":
        if not user:
            return await interaction.followup.send("❌ حدد العضو باستخدام `user`.")
        if role in user.roles:
            return await interaction.followup.send(f"⚠️ {user.mention} مسؤول قروبات بالفعل!")
        await user.add_roles(role)
        return await interaction.followup.send(f"✅ {user.mention} أصبح **مسؤول قروبات** 👑")

    if action == "remove":
        if not user:
            return await interaction.followup.send("❌ حدد العضو باستخدام `user`.")
        await user.remove_roles(role)
        return await interaction.followup.send(f"✅ تم إزالة صلاحيات مسؤول القروبات من {user.mention}")

    if action == "list":
        await guild.chunk()
        managers = [m for m in guild.members if role in m.roles]
        if not managers:
            return await interaction.followup.send("📋 لا يوجد مسؤولو قروبات حالياً.")
        await interaction.followup.send(
            f"**👑 مسؤولو القروبات ({len(managers)})**\n" +
            "\n".join(f"• {m.mention}" for m in managers)
        )

# ── /setup-rooms ──────────────────────────────────────────────────────────────

@bot.tree.command(name="setup-rooms", description="إنشاء شات الأدمن وقناة Top-5 اليومية")
@app_commands.default_permissions(administrator=True)
async def setup_rooms(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    guild_id = str(guild.id)

    manager_role = discord.utils.get(guild.roles, name=MANAGER_ROLE)
    if not manager_role:
        manager_role = await guild.create_role(
            name=MANAGER_ROLE, color=discord.Color(0xE74C3C), hoist=True, mentionable=True,
            permissions=discord.Permissions(manage_roles=True, manage_channels=True,
                                            manage_messages=True, mute_members=True, move_members=True)
        )

    admin_chat = (
        discord.utils.get(guild.text_channels, name="شات-الأدمن") or
        discord.utils.get(guild.text_channels, name="💬│شات-الأدمن") or
        await guild.create_text_channel(
            "💬│شات-الأدمن", topic="قناة خاصة لمسؤولي القروبات",
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                manager_role: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                          read_message_history=True, manage_messages=True),
            }
        )
    )

    top5_channel = (
        discord.utils.get(guild.text_channels, name="🏆│أفضل-5-تيمات") or
        await guild.create_text_channel(
            "🏆│أفضل-5-تيمات", topic="يتحدث كل يوم بأفضل 5 تيمات",
            overwrites={
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=True, read_message_history=True, send_messages=False),
            }
        )
    )

    set_guild_config(guild_id, adminChatId=str(admin_chat.id), top5ChannelId=str(top5_channel.id))

    # Send initial top-5
    await guild.chunk()
    for role in guild.roles:
        if role.name.startswith("تيم | "):
            tn = role.name.replace("تيم | ", "")
            if not get_team(guild_id, tn):
                upsert_team(guild_id, tn, teamName=tn, roleColor=str(role.color))
    top = get_top_teams(guild_id, 5)
    if top:
        icon_url = guild.icon.url if guild.icon else None
        img_bytes = await generate_top_teams_image(top, guild.name, icon_url)
        await top5_channel.send(
            content="🏆 **أفضل 5 تيمات | يتحدث كل يوم تلقائياً**",
            file=discord.File(io.BytesIO(img_bytes), filename="top-teams.png")
        )

    await interaction.followup.send(
        f"✅ **تم إعداد الغرف بنجاح!**\n\n"
        f"💬 شات الأدمن: {admin_chat.mention}\n"
        f"🏆 قناة Top-5: {top5_channel.mention}\n"
        f"👑 رول مسؤول قروبات: {manager_role.mention}\n\n"
        f"قناة Top-5 ستتحدث تلقائياً كل يوم منتصف الليل."
    )

# ── /team-customize ───────────────────────────────────────────────────────────

@bot.tree.command(name="team-image", description="تعيين صورة لتيمك — لراعي القروب فقط")
@app_commands.describe(team="اسم التيم", url="رابط الصورة")
async def team_image(interaction: discord.Interaction, team: str, url: str = None):
    await interaction.response.defer()
    guild = interaction.guild
    invoker = guild.get_member(interaction.user.id)
    if not is_owner_or_manager(invoker, team):
        return await interaction.followup.send(f"❌ فقط **راعي تيم {team}** أو **مسؤول قروبات** يمكنهم تعيين الصورة.")
    team_role = discord.utils.get(guild.roles, name=f"تيم | {team}")
    if not team_role:
        return await interaction.followup.send(f"❌ ما وجدت تيم باسم **{team}**!")

    # Check for attachment in the interaction
    image_url = url
    if not image_url:
        return await interaction.followup.send("❌ أدخل رابط الصورة أو استخدم أمر البريفكس `-صورة {team}` مع إرفاق صورة.")

    existing = get_team(str(guild.id), team) or {}
    upsert_team(str(guild.id), team, teamName=team,
                points=existing.get("points", 0), activity=existing.get("activity", 0),
                roleColor=str(team_role.color), ownerId=existing.get("ownerId"), iconUrl=image_url)
    await interaction.followup.send(f"🖼️ تم تعيين صورة تيم **{team}** بنجاح!\nستظهر في `/top-teams` والتحديث اليومي ✅")

# ── /team-preview ─────────────────────────────────────────────────────────────

@bot.tree.command(name="team-preview", description="معاينة بطاقة تيمك في Top-5")
@app_commands.describe(name="اسم التيم")
async def team_preview(interaction: discord.Interaction, name: str):
    await interaction.response.defer()
    guild = interaction.guild
    data = get_team(str(guild.id), name)
    if not data:
        return await interaction.followup.send(f"❌ لا توجد بيانات للتيم **{name}**.\nاستخدم `/team-image` أولاً.")
    icon_url = guild.icon.url if guild.icon else None
    sample = {**data, "points": data.get("points") or 100, "activity": data.get("activity") or 50}
    img_bytes = await generate_top_teams_image([sample], guild.name, icon_url)
    await interaction.followup.send(
        content=f"👁️ معاينة بطاقة تيم **{name}**",
        file=discord.File(io.BytesIO(img_bytes), filename="preview.png")
    )

# ═══════════════════════════════════════════════════════════════════════════════
# PREFIX COMMANDS  (-)
# ═══════════════════════════════════════════════════════════════════════════════

@bot.command(name="نائب")
async def prefix_vice(ctx, user: discord.Member = None, *, team: str = ""):
    if not user or not team:
        return await ctx.reply("❌ الاستخدام: `-نائب @عضو اسم-التيم`")
    is_owner = any(r.name == f"راعي | {team}" for r in ctx.author.roles)
    if not is_owner and not is_global_manager(ctx.author):
        return await ctx.reply("❌ فقط **راعي القروب** أو **مسؤول قروبات** يمكنهم تعيين النائب.")
    guild = ctx.guild
    team_role = discord.utils.get(guild.roles, name=f"تيم | {team}")
    vice_role = discord.utils.get(guild.roles, name=f"نائب | {team}")
    if not team_role or not vice_role:
        return await ctx.reply(f"❌ ما وجدت تيم باسم **{team}**")
    old = [m for m in guild.members if vice_role in m.roles]
    for m in old:
        await m.remove_roles(vice_role)
    if team_role not in user.roles:
        await user.add_roles(team_role)
    await user.add_roles(vice_role)
    await ctx.reply(f"✅ {user.mention} أصبح **نائب القروب** لتيم **{team}** 🥈")

@bot.command(name="مسؤول")
async def prefix_mod(ctx, user: discord.Member = None, *, team: str = ""):
    if not user or not team:
        return await ctx.reply("❌ الاستخدام: `-مسؤول @عضو اسم-التيم`")
    if not can_manage_team(ctx.author, team):
        return await ctx.reply("❌ فقط **راعي القروب** أو **نائبه** يمكنهم تعيين مسؤول القروب.")
    guild = ctx.guild
    team_role = discord.utils.get(guild.roles, name=f"تيم | {team}")
    mod_role  = discord.utils.get(guild.roles, name=f"مسؤول | {team}")
    if not team_role or not mod_role:
        return await ctx.reply(f"❌ ما وجدت تيم باسم **{team}**")
    if team_role not in user.roles:
        await user.add_roles(team_role)
    await user.add_roles(mod_role)
    await ctx.reply(f"✅ {user.mention} أصبح **مسؤول القروب** لتيم **{team}** 🛡️")

@bot.command(name="عضو")
async def prefix_member(ctx, user: discord.Member = None, *, team: str = ""):
    if not user or not team:
        return await ctx.reply("❌ الاستخدام: `-عضو @عضو اسم-التيم`")
    if not can_manage_team(ctx.author, team):
        return await ctx.reply("❌ ليس لديك صلاحية إضافة أعضاء لهذا التيم.")
    role = discord.utils.get(ctx.guild.roles, name=f"تيم | {team}")
    if not role:
        return await ctx.reply(f"❌ ما وجدت تيم باسم **{team}**")
    if role in user.roles:
        return await ctx.reply(f"⚠️ {user.mention} موجود في **{team}** بالفعل.")
    await user.add_roles(role)
    await ctx.reply(f"✅ {user.mention} انضم إلى تيم **{team}** 🎉")

@bot.command(name="طرد")
async def prefix_kick(ctx, user: discord.Member = None, *, team: str = ""):
    if not user or not team:
        return await ctx.reply("❌ الاستخدام: `-طرد @عضو اسم-التيم`")
    if not can_manage_team(ctx.author, team):
        return await ctx.reply("❌ ليس لديك صلاحية إزالة أعضاء من هذا التيم.")
    prefixes = ["تيم", "نائب", "مسؤول", "راعي"]
    roles = [r for p in prefixes for r in user.roles if r.name == f"{p} | {team}"]
    for r in roles:
        await user.remove_roles(r)
    await ctx.reply(f"✅ تم طرد {user.mention} من تيم **{team}** 👋")

@bot.command(name="نقاط")
async def prefix_points(ctx, sign: str = "", amount: str = "0", *, team: str = ""):
    if not sign or not team:
        return await ctx.reply("❌ الاستخدام: `-نقاط + 100 اسم-التيم`")
    if not is_global_manager(ctx.author):
        return await ctx.reply("❌ فقط **مسؤول قروبات** يمكنه إضافة/خصم نقاط.")
    try:
        pts_val = int(amount)
    except ValueError:
        return await ctx.reply("❌ المقدار يجب أن يكون رقماً.")
    guild_id = str(ctx.guild.id)
    team_role = discord.utils.get(ctx.guild.roles, name=f"تيم | {team}")
    if not team_role:
        return await ctx.reply(f"❌ ما وجدت تيم باسم **{team}**")
    if not get_team(guild_id, team):
        upsert_team(guild_id, team, teamName=team, points=0, activity=0, roleColor=str(team_role.color))
    old = get_team(guild_id, team).get("points", 0)
    pts = pts_val if sign == "+" else -pts_val
    updated = add_points(guild_id, team, pts)
    emoji = "⬆️" if sign == "+" else "⬇️"
    await ctx.reply(f"{emoji} **{team}**: `{old}` ← `{updated.get('points', 0)}` نقطة")

@bot.command(name="صورة")
async def prefix_image(ctx, *, team: str = ""):
    if not team:
        return await ctx.reply("❌ الاستخدام: `-صورة اسم-التيم` مع إرفاق صورة")
    is_owner = any(r.name == f"راعي | {team}" for r in ctx.author.roles)
    if not is_owner and not is_global_manager(ctx.author):
        return await ctx.reply("❌ فقط **راعي القروب** أو **مسؤول قروبات** يمكنهم تعيين صورة التيم.")
    guild_id = str(ctx.guild.id)
    team_role = discord.utils.get(ctx.guild.roles, name=f"تيم | {team}")
    if not team_role:
        return await ctx.reply(f"❌ ما وجدت تيم باسم **{team}**")
    attachment = ctx.message.attachments[0] if ctx.message.attachments else None
    url_in_content = next((w for w in ctx.message.content.split() if w.startswith("http")), None)
    image_url = attachment.url if attachment else url_in_content
    if not image_url:
        return await ctx.reply("❌ ارفع صورة مع الأمر أو أدخل رابط مباشر.")
    existing = get_team(guild_id, team) or {}
    upsert_team(guild_id, team, teamName=team,
                points=existing.get("points", 0), activity=existing.get("activity", 0),
                roleColor=str(team_role.color), iconUrl=image_url)
    await ctx.reply(f"🖼️ تم تعيين صورة تيم **{team}** بنجاح! ستظهر في `/top-teams` ✅")

@bot.command(name="رمز")
async def prefix_icon(ctx, emoji: str = "", *, team: str = ""):
    if not emoji or not team:
        return await ctx.reply("❌ الاستخدام: `-رمز ⚔️ اسم-التيم`")
    is_owner = any(r.name == f"راعي | {team}" for r in ctx.author.roles)
    if not is_owner and not is_global_manager(ctx.author):
        return await ctx.reply("❌ فقط **راعي القروب** يمكنه تعيين رمز الرول.")
    if ctx.guild.premium_tier < 2:
        return await ctx.reply(
            f"⚠️ رمز الرول يحتاج بوست مستوى 2.\n"
            f"مستوى سيرفرك: **{ctx.guild.premium_tier}**\n"
            f"💡 استخدم `-صورة {team}` لتعيين صورة التيم بدون بوست."
        )
    prefixes = ["تيم", "راعي", "نائب", "مسؤول", "قائد"]
    updated = 0
    for p in prefixes:
        role = discord.utils.get(ctx.guild.roles, name=f"{p} | {team}")
        if role:
            try:
                await role.edit(unicode_emoji=emoji)
                updated += 1
            except Exception:
                pass
    await ctx.reply(f"🎨 تم تعيين رمز **{emoji}** على {updated} رولات لتيم **{team}** ✅")

@bot.command(name="مساعدة")
async def prefix_help(ctx):
    await ctx.reply(
        "**📋 أوامر البريفكس `-`**\n\n"
        "**إدارة الأعضاء:**\n"
        "`-عضو @عضو [تيم]` — إضافة عضو\n"
        "`-طرد @عضو [تيم]` — طرد عضو\n"
        "`-نائب @عضو [تيم]` — تعيين نائب القروب\n"
        "`-مسؤول @عضو [تيم]` — تعيين مسؤول القروب\n\n"
        "**تخصيص التيم (راعي القروب):**\n"
        "`-صورة [تيم]` + إرفاق صورة — صورة التيم في Top-5\n"
        "`-رمز ⚔️ [تيم]` — رمز رولات التيم (يحتاج بوست مستوى 2)\n\n"
        "**النقاط (مسؤول قروبات):**\n"
        "`-نقاط + [عدد] [تيم]` — إضافة نقاط\n"
        "`-نقاط - [عدد] [تيم]` — خصم نقاط\n\n"
        "`-مساعدة` — عرض هذه القائمة"
    )

# ── Run ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_BOT_TOKEN environment variable is not set!")
    bot.run(TOKEN)
