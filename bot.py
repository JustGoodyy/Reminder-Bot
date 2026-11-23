import logging
import os
import time
from pathlib import Path

import discord


def load_settings():
    settings = dict(os.environ)
    for filename in ("bot.env", ".env"):
        path = Path(__file__).with_name(filename)
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                key, separator, value = line.partition("=")
                if separator and not key.lstrip().startswith("#"):
                    settings.setdefault(key.strip(), value.strip())
            break
    return settings


settings = load_settings()


def ids(key):
    try:
        return {int(value.strip()) for value in settings.get(key, "").split(",") if value.strip()}
    except ValueError:
        raise SystemExit(f"Isi {key} dengan ID angka Discord, pisahkan dengan koma.") from None


try:
    guild_id = int(settings.get("GUILD_ID", ""))
except ValueError:
    raise SystemExit("Isi GUILD_ID dengan ID server di bot.env di folder bot.py atau di panel hosting.") from None
if not settings.get("DISCORD_TOKEN", "").strip():
    raise SystemExit("Isi DISCORD_TOKEN di bot.env di folder bot.py atau di panel hosting.")
users, roles, rooms = ids("USER_IDS"), ids("ROLE_IDS"), ids("ROOM_IDS")
if not (users or roles):
    raise SystemExit("Isi USER_IDS atau ROLE_IDS.")

intents = discord.Intents.none()
intents.guilds = intents.voice_states = intents.members = True
bot = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())
log = logging.getLogger("discord.voice_notice")


@bot.event
async def on_ready():
    guild = bot.get_guild(guild_id)
    if guild is None:
        log.warning("GUILD_ID=%s tidak ditemukan. Periksa ID server dan keanggotaan bot.", guild_id)
        return
    log.info("Siap di %s. Keluar lalu masuk kembali ke voice room untuk menguji.", guild.name)
    for room_id in sorted(rooms):
        channel = guild.get_channel(room_id)
        if isinstance(channel, discord.VoiceChannel):
            log.info("Room dipantau: %s (%s)", channel.name, room_id)
        else:
            log.warning("ROOM_IDS: %s tidak ditemukan sebagai voice room biasa.", room_id)
    for user_id in sorted(users):
        target = guild.get_member(user_id)
        if target:
            log.info("Penerima USER_IDS: %s (%s)", target.display_name, user_id)
        else:
            log.warning("USER_IDS: %s tidak ditemukan di daftar anggota server.", user_id)
    for role_id in sorted(roles):
        role = guild.get_role(role_id)
        if role:
            log.info("Penerima ROLE_IDS: %s (%s)", role.name, role_id)
        else:
            log.warning("ROLE_IDS: %s tidak ditemukan di server.", role_id)


class Delay(discord.ui.Modal, title="Tunda masuk room"):
    reason = discord.ui.TextInput(label="Alasan untuk anggota yang masuk", max_length=450,
                                  style=discord.TextStyle.paragraph)

    def __init__(self, member, room):
        super().__init__()
        self.member = member
        self.room = room

    async def on_submit(self, interaction):
        await interaction.response.defer()
        try:
            await self.member.send(f"{interaction.user.display_name} menunda masuk {self.room.name}.\n"
                                   f"Alasan: {self.reason.value}")
            reply = "Alasanmu sudah dikirim."
        except discord.HTTPException:
            reply = "DM gagal dikirim. Coba hubungi anggota tersebut langsung."
        await interaction.followup.send(reply)


async def voice_link(room):
    try:
        invite = await room.create_invite(max_age=900, max_uses=1, unique=True,
                                          reason="Tombol Join pada notifikasi voice")
        return discord.ui.Button(label="Join", url=invite.url)
    except discord.HTTPException as error:
        log.warning("Undangan ke %s gagal (kode %s). Periksa izin Create Invite.",
                    room.name, error.code)
        return discord.ui.Button(label="Buka room", url=room.jump_url)


class VoiceSession:
    def __init__(self, member, room, started):
        self.member = member
        self.room = room
        self.started = started
        self.ended = None
        self.cards = []

    def duration(self):
        end = self.ended if self.ended is not None else time.time()
        minutes, seconds = divmod(max(0, int(end - self.started)), 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02}"

    def embed(self):
        active = self.ended is None
        name = discord.utils.escape_markdown(self.member.display_name)
        room_name = discord.utils.escape_markdown(self.room.name)
        card = discord.Embed(
            title=room_name,
            description=f"**{name}** " + ("masuk ke voice room." if active else "telah meninggalkan room."),
            colour=0x24A98B if active else 0x65758B,
        )
        card.set_author(name=self.room.guild.name)
        card.set_thumbnail(url=self.member.display_avatar.url)
        card.add_field(name="Masuk", value=f"<t:{int(self.started)}:T>")
        if active:
            card.add_field(name="Sejak", value=f"<t:{int(self.started)}:R>")
            card.set_footer(text="Join dan Tunda tersedia 15 menit pertama.")
        else:
            card.add_field(name="Keluar", value=f"<t:{int(self.ended)}:T>")
            card.add_field(name="Total durasi", value=f"`{self.duration()}`")
        return card

    async def close_card(self, message, view):
        view.stop()
        try:
            await message.edit(embed=self.embed(), view=None)
        except discord.HTTPException as error:
            log.warning("Gagal memperbarui kartu sesi (kode %s).", error.code)


sessions = {}


class Notice(discord.ui.View):
    def __init__(self, session):
        super().__init__(timeout=None)
        self.session = session
        self.member = session.member
        self.room = session.room

    async def interaction_check(self, interaction):
        if self.session.ended is not None:
            await interaction.response.send_message(f"Sesi selesai. Durasi total: `{self.session.duration()}`.",
                                                    ephemeral=True)
            return False
        return True

    async def prepare_join(self, target):
        source = target.voice.channel if target.voice else None
        if source and source != self.room and self.room.permissions_for(self.room.guild.me).move_members:
            return
        self.remove_item(self.join)
        self.add_item(await voice_link(self.room))

    @discord.ui.button(label="Join", style=discord.ButtonStyle.success)
    async def join(self, interaction, button):
        if time.time() - self.session.started >= 900:
            await interaction.response.send_message("Tombol Join sudah kedaluwarsa.", ephemeral=True)
            return
        guild = self.room.guild
        room = guild.get_channel(self.room.id)
        target = guild.get_member(interaction.user.id)
        if not room or not target:
            await interaction.response.send_message("Room atau anggota sudah tidak tersedia.")
            return
        permissions = room.permissions_for(target)
        if not (permissions.view_channel and permissions.connect):
            await interaction.response.send_message("Kamu belum punya akses ke voice room ini.")
            return
        source = target.voice.channel if target.voice else None
        if source == room:
            await interaction.response.send_message(f"Kamu sudah berada di {room.name}.")
            return
        if room.user_limit and len(room.members) >= room.user_limit:
            await interaction.response.send_message("Room sedang penuh. Coba lagi setelah ada tempat.")
            return
        await interaction.response.defer(thinking=True)
        if source:
            try:
                await target.move_to(room, reason="Anggota menekan Join di DM")
            except discord.HTTPException as error:
                log.info("Pindah voice gagal (kode %s), memakai tautan room.", error.code)
            else:
                await interaction.followup.send(f"Kamu sudah dipindahkan ke {room.name}.")
                return
        links = discord.ui.View()
        links.add_item(await voice_link(room))
        await interaction.followup.send(f"Bergabung ke {room.name} lewat tombol ini.", view=links)

    @discord.ui.button(label="Tunda", style=discord.ButtonStyle.secondary)
    async def delay(self, interaction, button):
        if time.time() - self.session.started >= 900:
            await interaction.response.send_message("Tombol Tunda sudah kedaluwarsa.", ephemeral=True)
            return
        await interaction.response.send_modal(Delay(self.member, self.room))


@bot.event
async def on_voice_state_update(member, before, after):
    room = after.channel
    if member.bot or member.guild.id != guild_id or before.channel == room:
        return
    now = time.time()
    previous = sessions.pop(member.id, None)
    monitored = isinstance(room, discord.VoiceChannel) and (not rooms or room.id in rooms)
    session = None
    if monitored:
        session = VoiceSession(member, room, now)
        sessions[member.id] = session
    if previous is not None:
        previous.ended = now
        for message, view in previous.cards:
            await previous.close_card(message, view)
        previous.cards.clear()
    if not isinstance(room, discord.VoiceChannel):
        return
    log.info("Voice masuk: %s -> %s (%s)", member.display_name, room.name, room.id)
    if session is None:
        log.info("Room dilewati karena ID tidak ada di ROOM_IDS.")
        return
    if not member.guild.chunked:
        await member.guild.chunk()
    eligible = 0
    for target in member.guild.members:
        if session.ended is not None:
            return
        if target.id not in users and not any(role.id in roles for role in target.roles):
            continue
        if target.bot or target == member:
            log.info("Melewati %s (bot atau anggota yang baru masuk).", target.display_name)
            continue
        permissions = room.permissions_for(target)
        if not (permissions.view_channel and permissions.connect):
            log.info("Melewati %s: View Channel=%s, Connect=%s.", target.display_name,
                     permissions.view_channel, permissions.connect)
            continue
        eligible += 1
        try:
            view = Notice(session)
            await view.prepare_join(target)
            if session.ended is not None:
                return
            message = await target.send(embed=session.embed(), view=view)
            if session.ended is None:
                session.cards.append((message, view))
            else:
                await session.close_card(message, view)
            log.info("DM terkirim ke %s (%s).", target.display_name, target.id)
        except discord.HTTPException as error:
            log.warning("DM ke %s gagal (HTTP %s, kode Discord %s).",
                        target.display_name, error.status, error.code)
    if eligible == 0:
        log.info("Tidak ada penerima yang memenuhi konfigurasi dan izin room.")


bot.run(settings["DISCORD_TOKEN"])
