"""Local-only, atomic cache generation for Subsonic audio and cover files."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

# Approved inputs keep the media parser away from playlist and manifest demuxers.
AUDIO_INPUTS = {
    ".aac": "aac",
    ".aif": "aiff",
    ".aiff": "aiff",
    ".alac": "mov",
    ".flac": "flac",
    ".m4a": "mov",
    ".mp3": "mp3",
    ".mp4": "mov",
    ".oga": "ogg",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".wav": "wav",
    ".webm": "matroska",
}
AUDIO_OUTPUTS = {
    "aac": ("adts", "aac", "audio/aac"),
    "m4a": ("mp4", "aac", "audio/mp4"),
    "mp3": ("mp3", "libmp3lame", "audio/mpeg"),
    "ogg": ("ogg", "libvorbis", "audio/ogg"),
    "opus": ("opus", "libopus", "audio/ogg"),
}
_BIT_RATES = (16, 24, 32, 48, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_CONVERSIONS = threading.BoundedSemaphore(2)
_KEY_LOCKS = tuple(threading.Lock() for _ in range(64))


class MediaCacheError(Exception):
    pass


def _cache_file(
    data_dir: Path,
    source: Path,
    extension: str,
    profile: str,
    write: Callable[[Path], None],
) -> Path:
    info = source.stat()
    key = hashlib.sha256(
        f"{source.relative_to(data_dir.resolve())}:{info.st_size}:{info.st_mtime_ns}:{profile}".encode()
    ).hexdigest()
    cache_dir = data_dir / "cache" / "subsonic" / key[:2]
    if not cache_dir.resolve().is_relative_to(data_dir.resolve()):
        raise MediaCacheError("Media cache directory is unavailable")
    cache_dir.mkdir(parents=True, exist_ok=True)
    result = cache_dir / f"{key}.{extension}"
    if result.is_file() and not result.is_symlink():
        return result
    lock = _KEY_LOCKS[int(key[:2], 16) % len(_KEY_LOCKS)]
    if not lock.acquire(timeout=2):
        raise MediaCacheError("Media is being prepared. Try again shortly.")
    try:
        if result.is_file() and not result.is_symlink():
            return result
        if not _CONVERSIONS.acquire(timeout=2):
            raise MediaCacheError("Media conversion is busy. Try again shortly.")
        try:
            if shutil.disk_usage(cache_dir).free < 256 * 1024 * 1024:
                raise MediaCacheError("Media cache storage is full")
            descriptor, temp_name = tempfile.mkstemp(dir=cache_dir, suffix=f".{extension}.tmp")
            os.close(descriptor)
            temp_path = Path(temp_name)
            try:
                write(temp_path)
                if not temp_path.stat().st_size:
                    raise MediaCacheError("Media conversion produced an empty file")
                temp_path.replace(result)
            finally:
                temp_path.unlink(missing_ok=True)
        finally:
            _CONVERSIONS.release()
    finally:
        lock.release()
    return result


def _ffmpeg(arguments: list[str], *, timeout: int, failure: str) -> None:
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise MediaCacheError("Media conversion is unavailable")
    command = [
        executable,
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-protocol_whitelist",
        "file",
        *arguments,
    ]
    try:
        subprocess.run(  # noqa: S603 -- fixed executable and allowlisted input/output arguments
            command,
            env={},
            check=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, OSError):
        raise MediaCacheError(failure) from None


def transcode_audio(data_dir: Path, source: Path, target: str, max_rate: int) -> tuple[Path, str]:
    demuxer = AUDIO_INPUTS.get(source.suffix.lower())
    if demuxer is None:
        raise MediaCacheError("Source audio format cannot be transcoded")
    output_format, encoder, mime = AUDIO_OUTPUTS[target]
    # A small set of standard profiles bounds cache variants per source.
    bitrate = max((rate for rate in _BIT_RATES if rate <= (max_rate or 192)), default=16)

    def write(output: Path) -> None:
        output_flags = ["-movflags", "+faststart"] if target == "m4a" else []
        input_flags = ["-enable_drefs", "0"] if demuxer == "mov" else []
        arguments = [
            *input_flags,
            "-f",
            demuxer,
            "-threads",
            "1",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-c:a",
            encoder,
            "-threads",
            "1",
            "-ac",
            "2",
            "-b:a",
            f"{bitrate}k",
            *output_flags,
            "-fs",
            str(100 * 1024 * 1024),
            "-f",
            output_format,
            str(output),
        ]
        _ffmpeg(arguments, timeout=120, failure="Audio transcoding failed")
        if output.stat().st_size >= 100 * 1024 * 1024:
            raise MediaCacheError("Transcoded audio exceeds the cache file size limit")

    return _cache_file(data_dir, source, target, f"audio-1-{target}-{bitrate}", write), mime


_IMAGE_INPUTS = {
    ".jpg": "jpeg_pipe",
    ".jpeg": "jpeg_pipe",
    ".png": "png_pipe",
    ".webp": "webp_pipe",
    ".gif": "gif",
    ".bmp": "bmp_pipe",
}


def thumbnail(data_dir: Path, source: Path, requested_size: int) -> Path:
    demuxer = _IMAGE_INPUTS.get(source.suffix.lower())
    if demuxer is None:
        raise MediaCacheError("Cover image format cannot be resized")

    def write(output: Path) -> None:
        resize = (
            f"scale=w='min(iw,{requested_size})':h='min(ih,{requested_size})'"
            ":force_original_aspect_ratio=decrease"
        )
        arguments = [
            "-f",
            demuxer,
            "-threads",
            "1",
            "-max_pixels",
            "16000000",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map_metadata",
            "-1",
            "-filter_threads",
            "1",
            "-vf",
            resize,
            "-frames:v",
            "1",
            "-threads",
            "1",
            "-c:v",
            "mjpeg",
            "-q:v",
            "3",
            "-f",
            "image2",
            "-update",
            "1",
            str(output),
        ]
        _ffmpeg(arguments, timeout=15, failure="Cover image is unavailable")

    return _cache_file(data_dir, source, "jpg", f"cover-2-{requested_size}", write)
