"""Prepare one public YouTube audio track for FFmpeg in a temporary directory."""

import asyncio
import socket
import sys
from contextlib import redirect_stdout
from pathlib import Path
from urllib.error import HTTPError


class AudioError(Exception):
    """A playback failure suitable for displaying in Discord."""


MAX_AUDIO_BYTES = 48 * 1024 * 1024
PREPARE_TIMEOUT = 90
AUDIO_NAME = "track.media"


def download_track(url, directory):
    from pytubefix import YouTube
    from pytubefix import exceptions as pt

    received = 0

    def check_size(stream, chunk, remaining):
        nonlocal received
        received += len(chunk)
        if received > MAX_AUDIO_BYTES:
            raise AudioError("Audio melebihi batas 48 MiB untuk penyimpanan sementara.")

    try:
        video = YouTube(url, on_progress_callback=check_size, allow_oauth_cache=False)
        streams = video.streams.filter(only_audio=True)
        stream = (streams.get_default_audio_track() or streams).order_by("abr").last()
        if stream is None:
            raise AudioError("YouTube tidak menyediakan trek audio untuk video ini.")
        expected = stream.filesize
        if expected > MAX_AUDIO_BYTES:
            raise AudioError("Audio melebihi batas 48 MiB untuk penyimpanan sementara.")
        path = stream.download(output_path=str(directory), filename=AUDIO_NAME,
                               skip_existing=False, timeout=12, max_retries=0)
        if not path or not received or (not stream.is_sabr and expected and received < expected):
            raise AudioError("YouTube mengakhiri transfer sebelum audio selesai diterima.")
    except (pt.BotDetection, pt.LoginRequired, pt.PoTokenRequired) as exc:
        raise AudioError("YouTube meminta login atau verifikasi dari koneksi bot.") from exc
    except pt.VideoUnavailable as exc:
        raise AudioError("Video ini tidak tersedia untuk diputar dari hosting.") from exc
    except HTTPError as exc:
        raise AudioError(f"YouTube menolak permintaan audio (HTTP {exc.code}).") from exc


async def prepare_audio(url, directory):
    # A separate process lets /stop cancel blocking network reads during preparation.
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-B", str(Path(__file__).resolve()), url, str(directory),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(PREPARE_TIMEOUT):
            reply, _ = await proc.communicate()
    except TimeoutError as exc:
        raise AudioError("YouTube belum menyelesaikan persiapan audio dalam 90 detik.") from exc
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode:
        raise AudioError(reply.decode("utf-8", errors="replace").strip()
                         or "Proses pytubefix terhenti. Periksa memori dan dependensi hosting.")
    return str(Path(directory) / AUDIO_NAME)


if __name__ == "__main__":
    socket.setdefaulttimeout(12)
    try:
        with redirect_stdout(sys.stderr):
            download_track(sys.argv[1], Path(sys.argv[2]))
    except Exception as exc:
        message = str(exc) if isinstance(exc, AudioError) else (
            f"pytubefix gagal menyiapkan audio ({type(exc).__name__}).")
        print(message)
        sys.exit(1)
