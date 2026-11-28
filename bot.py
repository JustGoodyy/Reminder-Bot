import asyncio
import logging
import shutil
import tempfile
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import discord
from youtube_audio import AudioError, prepare_audio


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
music_guild = discord.Object(id=guild_id)


class ReminderClient(discord.Client):
    async def setup_hook(self):
        try:
            await tree.sync(guild=music_guild)
        except discord.HTTPException as error:
            log.warning("Sinkronisasi perintah katalog gagal (kode %s).", error.code)


bot = ReminderClient(intents=intents, allowed_mentions=discord.AllowedMentions.none())
tree = discord.app_commands.CommandTree(bot)
log = logging.getLogger("discord.voice_notice")
# Preferensi sumber berlaku selama proses bot berjalan.
source_by_user = {}


@tree.command(name="source", guild=music_guild, description="Pilih katalog untuk pencarianmu.")
@discord.app_commands.choices(katalog=[
    discord.app_commands.Choice(name="YouTube", value="YouTube"),
    discord.app_commands.Choice(name="Spotify", value="Spotify"),
])
async def choose_source(interaction: discord.Interaction, katalog: discord.app_commands.Choice[str]):
    source_by_user[interaction.user.id] = katalog.value
    await interaction.response.send_message(f"Katalog pencarianmu: {katalog.value}.", ephemeral=True)


async def search_catalog(http, source, query):
    if source == "YouTube":
        params = {"key": settings["YOUTUBE_API_KEY"], "part": "snippet", "type": "video",
                  "q": query, "maxResults": 5}
        async with http.get("https://www.googleapis.com/youtube/v3/search", params=params) as response:
            response.raise_for_status()
            payload = await response.json()
        from html import unescape
        results = []
        for item in payload.get("items", []):
            info = item["snippet"]
            results.append((unescape(info["title"]), unescape(info["channelTitle"]),
                            "https://www.youtube.com/watch?v=" + item["id"]["videoId"],
                            info["thumbnails"]["default"]["url"]))
        return results

    auth = aiohttp.BasicAuth(settings["SPOTIFY_CLIENT_ID"], settings["SPOTIFY_CLIENT_SECRET"])
    async with http.post("https://accounts.spotify.com/api/token", auth=auth,
                         data={"grant_type": "client_credentials"}) as response:
        response.raise_for_status()
        token = (await response.json())["access_token"]
    async with http.get("https://api.spotify.com/v1/search",
                        params={"q": query, "type": "track", "market": "ID", "limit": 5},
                        headers={"Authorization": "Bearer " + token}) as response:
        response.raise_for_status()
        payload = await response.json()
    return [(track["name"], ", ".join(a["name"] for a in track["artists"]),
             track["external_urls"]["spotify"], next((i["url"] for i in track["album"]["images"]), None))
            for track in payload["tracks"]["items"] if track]


music_locks = defaultdict(asyncio.Lock)
music_sessions = {}


class TrackAudio(discord.FFmpegOpusAudio):
    packet_count = 0
    first_packet = None
    track_dir = None

    def prime(self):
        self.first_packet = self.read()
        if not self.first_packet:
            raise AudioError("FFmpeg tidak menerima audio yang dapat diputar.")

    def cleanup(self):
        try:
            super().cleanup()
        finally:
            if self.track_dir is not None:
                self.track_dir.cleanup()
                self.track_dir = None

    def read(self):
        if self.first_packet:
            packet, self.first_packet = self.first_packet, None
            return packet
        packet = super().read()
        while packet.startswith((b"OpusHead", b"OpusTags")):
            packet = super().read()
        if packet:
            self.packet_count += 1
            if self.packet_count in (1, 250):
                log.info("Audio: FFmpeg menghasilkan %s paket Opus.", self.packet_count)
        return packet


async def dismiss_response(interaction):
    try:
        await interaction.delete_original_response()
    except discord.NotFound:
        pass
    except discord.HTTPException as error:
        log.warning("Gagal menutup pesan musik (kode %s).", error.code)


class SongChoice(discord.ui.Button):
    def __init__(self, index, title, artist, url):
        super().__init__(label=f"{index} · Pilih Lagu", style=discord.ButtonStyle.primary)
        self.title, self.artist, self.track_url = title, artist, url

    async def callback(self, interaction):
        picker = self.view
        if interaction.user.id != picker.search.user.id:
            await interaction.response.send_message("Gunakan /cari untuk memilih lagumu.", ephemeral=True)
            return
        if picker.source == "Spotify":
            await picker.choose_youtube_version(interaction, self.title, self.artist)
        else:
            await start_track(interaction, self.title, self.track_url, picker)


class SongPicker(discord.ui.View):
    def __init__(self, search, source):
        super().__init__(timeout=300)
        self.search, self.source = search, source
        self.selected = False
        self.selection_lock = asyncio.Lock()

    async def choose_youtube_version(self, interaction, title, artist):
        await interaction.response.defer()
        async with self.selection_lock:
            if self.selected:
                return
            try:
                results = await catalog_results("YouTube", f"{artist} {title}")
            except (aiohttp.ClientError, TimeoutError, KeyError, ValueError):
                await interaction.followup.send("Pencarian versi YouTube gagal. Coba lagi.", ephemeral=True)
                return
            if not results:
                await interaction.followup.send("Versi YouTube untuk pilihan ini belum ditemukan.", ephemeral=True)
                return
            cards, picker = results_view(self.search, "YouTube", results)
            await self.search.edit_original_response(content="Pilih versi YouTube yang ingin diputar.",
                                                     embeds=cards, view=picker)
            self.selected = True
            self.stop()


@tree.command(name="tes_suara", guild=music_guild, description="Putar nada uji selama lima detik di voice room kamu.")
async def test_tone(interaction: discord.Interaction):
    await start_track(interaction, "Nada uji 440 Hz", None)


async def wait_for_voice_encryption(voice):
    # discord.py 2.7.1 uses this same predicate when encrypting outbound Opus.
    state = getattr(voice, "_connection", None)
    for attempt in range(51):
        if getattr(state, "can_encrypt", False):
            log.info("Voice: DAVE siap (discord.py %s).", discord.__version__)
            return True
        if not voice.is_connected() or attempt == 50:
            break
        await asyncio.sleep(0.2)
    log.warning("Voice: DAVE belum siap (discord.py %s, protokol=%s).",
                discord.__version__, getattr(state, "dave_protocol_version", "tidak tersedia"))
    return False


async def music_status(interaction, content):
    try:
        await interaction.edit_original_response(content=content)
    except discord.HTTPException as error:
        # Ephemeral interaction tokens can expire while a song is waiting.
        log.info("Pesan status musik tidak tersedia (kode %s).", error.code)


async def create_audio(ffmpeg, video_url):
    track_dir = None
    audio = None
    try:
        if video_url is None:
            source = "sine=frequency=440:sample_rate=48000:duration=5"
            options = "-nostdin -f lavfi"
        else:
            track_dir = tempfile.TemporaryDirectory(prefix="si-reminder-")
            source = await prepare_audio(video_url, track_dir.name)
            options = "-nostdin"
        audio = TrackAudio(source, executable=ffmpeg, before_options=options, options="-vn", bitrate=96)
        audio.track_dir = track_dir
        await asyncio.to_thread(audio.prime)
        return audio
    except BaseException:
        if audio is not None:
            audio.cleanup()
        elif track_dir is not None:
            track_dir.cleanup()
        raise


@dataclass
class SongRequest:
    interaction: discord.Interaction
    title: str
    url: str | None
    picker: SongPicker | None = None

    @property
    def label(self):
        return discord.utils.escape_markdown(self.title)


class MusicSession:
    def __init__(self, room, track):
        self.room = room
        self.guild = room.guild
        self.voice = self.guild.voice_client
        self.waiting = deque()
        self.stopping = False
        self.start(track)
        self.worker = asyncio.create_task(self.run())

    def start(self, track):
        self.current = track
        self.skipping = False
        self.is_playing = False
        self.task = asyncio.create_task(self.play(track))

    def stop_all(self):
        self.stopping = True
        removed = list(self.waiting)
        self.waiting.clear()
        self.task.cancel()
        return removed

    async def play(self, track):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise AudioError("FFmpeg tidak ditemukan di PATH proses bot.")
        member = track.interaction.user
        if not member.voice or member.voice.channel != self.room:
            raise AudioError("Pemesan sudah meninggalkan voice room. Lagu dilewati.")
        audio = await create_audio(ffmpeg, track.url)
        voice = None
        started = False
        try:
            if not member.voice or member.voice.channel != self.room:
                raise AudioError("Room pemesan berubah saat menyiapkan audio. Lagu dilewati.")
            voice = self.guild.voice_client
            if voice is None:
                voice = await self.room.connect(timeout=20, self_deaf=True)
            self.voice = voice
            if voice.channel != self.room or not voice.is_connected():
                raise AudioError("Koneksi voice room berubah. Pilih lagu lagi.")
            if not await wait_for_voice_encryption(voice):
                raise AudioError("Sesi suara terenkripsi belum siap. Periksa versi voice dengan python -m discord --version.")
            if self.guild.me.voice and self.guild.me.voice.mute:
                raise AudioError("Si Reminder sedang di-server mute. Minta moderator melepas Server Mute.")
            loop = asyncio.get_running_loop()
            finished = loop.create_future()
            sequence_start = voice.sequence

            def mark_finished(error):
                if not finished.done():
                    finished.set_result(error)

            def after(error):
                loop.call_soon_threadsafe(mark_finished, error)

            voice.play(audio, after=after)
            started = True
            self.is_playing = True
            if track.picker is not None:
                track.picker.stop()
                await dismiss_response(track.picker.search)
            await music_status(track.interaction, f"🎵 Musik diputar: **{track.label}** di {self.room.mention}.")
            error = await finished
            log.info("Audio selesai: paket=%s, RTP_delta=%s, error=%s", audio.packet_count,
                     (voice.sequence - sequence_start) % 65536, type(error).__name__ if error else "-")
            if error or not audio.packet_count:
                raise AudioError("Stream berhenti sebelum bisa diputar dengan baik.")
        finally:
            if started:
                # discord.py owns the source and cleans it up in its audio thread.
                voice.stop()
            else:
                audio.cleanup()

    async def run(self):
        while True:
            track = self.current
            try:
                await self.task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                await dismiss_response(track.interaction)
            except Exception as error:
                message = str(error) if isinstance(error, AudioError) else "Gagal memutar lagu. Periksa Console bot."
                log.warning("Pemutaran gagal (%s): %s", type(error).__name__, message)
                await music_status(track.interaction, message)
            else:
                await dismiss_response(track.interaction)
            finally:
                # A failed immediate selection can be retried from the same cards.
                if track.picker is not None and not track.picker.is_finished():
                    track.picker.selected = False

            async with music_locks[self.guild.id]:
                if self.waiting and not self.stopping:
                    self.start(self.waiting.popleft())
                    continue
                self.stopping = True
                try:
                    voice = self.guild.voice_client
                    if voice and (voice is self.voice or voice.channel == self.room):
                        await voice.disconnect(force=True)
                except (discord.DiscordException, OSError, TimeoutError) as error:
                    log.warning("Gagal menutup koneksi voice (%s).", type(error).__name__)
                finally:
                    music_sessions.pop(self.guild.id, None)
                return


async def start_track(interaction, title, video_url, picker=None):
    await interaction.response.defer(thinking=True, ephemeral=True)
    guild = interaction.guild
    async with music_locks[guild.id]:
        if picker is not None and picker.selected:
            await dismiss_response(interaction)
            return
        room = interaction.user.voice.channel if interaction.user.voice else None
        if not isinstance(room, discord.VoiceChannel):
            await music_status(interaction, "Masuk ke voice room dulu, lalu pilih lagu lagi.")
            return
        perms = room.permissions_for(guild.me)
        if not (perms.view_channel and perms.connect and perms.speak):
            await music_status(interaction, "Si Reminder perlu View Channel, Connect, dan Speak di room ini.")
            return
        session = music_sessions.get(guild.id)
        voice = guild.voice_client
        if (session and session.room != room) or (voice and voice.channel != room):
            await music_status(interaction, "Antrean aktif di room lain. Masuk ke room bot untuk menambah lagu.")
            return
        if session and session.stopping:
            await music_status(interaction, "Bot sedang menutup sesi. Pilih lagu lagi sebentar.")
            return
        if session and video_url is None:
            await music_status(interaction, "Ada sesi musik aktif. Tunggu selesai atau gunakan /stop sebelum tes suara.")
            return
        track = SongRequest(interaction, title, video_url, picker)
        if picker is not None:
            picker.selected = True
        if session is None:
            music_sessions[guild.id] = MusicSession(room, track)
            return
        # run() takes this same lock before starting the next request.
        session.waiting.append(track)
        if picker is not None:
            picker.stop()
            track.picker = None
            await dismiss_response(picker.search)
        await music_status(interaction, f"🎶 **{track.label}** masuk antrean di posisi {len(session.waiting)}.")


@tree.command(name="queue", guild=music_guild, description="Lihat lagu aktif dan urutan lagu berikutnya.")
async def show_queue(interaction: discord.Interaction):
    session = music_sessions.get(interaction.guild.id)
    if session is None or session.stopping:
        text = "Antrean musik kosong."
    else:
        state = "Musik diputar" if session.is_playing else "Sedang disiapkan"
        lines = [f"{state}: **{session.current.label[:150]}** di {session.room.mention}."]
        for position, track in enumerate(session.waiting, 1):
            if position > 10:
                lines.append(f"Dan {len(session.waiting) - 10} lagu lainnya.")
                break
            lines.append(f"{position}. {track.label[:150]}")
        if not session.waiting:
            lines.append("Belum ada lagu berikutnya.")
        text = "\n".join(lines)
    await interaction.response.send_message(text, ephemeral=True)


async def change_track(interaction, *, stop):
    await interaction.response.defer(thinking=True, ephemeral=True)
    guild = interaction.guild
    removed = []
    async with music_locks[guild.id]:
        session = music_sessions.get(guild.id)
        if session is None or session.stopping:
            await music_status(interaction, "Tidak ada sesi musik aktif.")
            return
        if not interaction.user.voice or interaction.user.voice.channel != session.room:
            await music_status(interaction, "Gunakan perintah ini dari voice room yang sama dengan bot.")
            return
        if not stop and (session.skipping or session.task.done()):
            await music_status(interaction, "Bot sedang beralih lagu.")
            return
        title = session.current.label
        if stop:
            removed = session.stop_all()
            message = f"⏹️ Musik **{title}** diberhentikan."
            if removed:
                message += f" {len(removed)} lagu dihapus dari antrean."
        else:
            session.skipping = True
            session.task.cancel()
            message = f"⏭️ Musik **{title}** dilewati."
    await music_status(interaction, message)
    for track in removed:
        await dismiss_response(track.interaction)


@tree.command(name="skip", guild=music_guild, description="Lewati lagu aktif dan lanjut ke lagu berikutnya.")
async def skip_song(interaction: discord.Interaction):
    await change_track(interaction, stop=False)


@tree.command(name="stop", guild=music_guild, description="Hentikan musik dan kosongkan antrean di server.")
async def stop_song(interaction: discord.Interaction):
    await change_track(interaction, stop=True)


async def catalog_results(source, query):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
        return await search_catalog(http, source, query)


def results_view(interaction, source, results):
    cards = []
    picker = SongPicker(interaction, source)
    for index, (title, artist, url, image) in enumerate(results, start=1):
        card = discord.Embed(title=f"{index}. {title}"[:256], url=url, description=artist[:512])
        card.set_footer(text=source)
        if image:
            card.set_thumbnail(url=image)
        cards.append(card)
        picker.add_item(SongChoice(index, title, artist, url))
    return cards, picker


@tree.command(name="cari", guild=music_guild, description="Cari lagu dan buka hasilnya di katalog pilihanmu.")
async def find_song(interaction: discord.Interaction, judul: str):
    source = source_by_user.get(interaction.user.id, "YouTube")
    keys = ("YOUTUBE_API_KEY",) if source == "YouTube" else ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "YOUTUBE_API_KEY")
    if not all(settings.get(k) for k in keys):
        await interaction.response.send_message(f"Admin perlu mengisi {' dan '.join(keys)} di hosting.",
                                                ephemeral=True)
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        results = await catalog_results(source, judul)
    except (aiohttp.ClientError, TimeoutError, KeyError, ValueError) as error:
        log.warning("Pencarian %s gagal (%s, status %s).", source, type(error).__name__,
                    getattr(error, "status", "-"))
        await interaction.followup.send(f"Pencarian {source} gagal. Cek kredensial, kuota, atau coba lagi.")
        return
    if not results:
        await interaction.followup.send("Tidak ada hasil. Coba judul atau nama artis lain.")
        return
    cards, picker = results_view(interaction, source, results)
    await interaction.edit_original_response(embeds=cards, view=picker)


@bot.event
async def on_ready():
    guild = bot.get_guild(guild_id)
    if guild is None:
        log.warning("GUILD_ID=%s tidak ditemukan. Periksa ID server dan keanggotaan bot.", guild_id)
        return
    log.info("Pemutar musik: pytubefix + FFmpeg.")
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
    if bot.user and member.id == bot.user.id and before.channel and before.channel != room:
        async with music_locks[member.guild.id]:
            session = music_sessions.get(member.guild.id)
            if session is None or session.stopping or session.room != before.channel:
                return
            removed = session.stop_all()
        for track in removed:
            await dismiss_response(track.interaction)
        return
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
