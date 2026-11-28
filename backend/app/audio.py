"""Decode, duration, heuristic ranking, and basic noise cleanup via ffmpeg.

Ranking uses simple energy features as a speech/noise *proxy*. It is not a
real voice-activity or lecture-hall quality model. Flags tell the student to
listen before trusting an auto pick.
"""

from __future__ import annotations

import logging
import math
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger("lectio.audio")

SAMPLE_RATE = 16000
FFMPEG_TIMEOUT = 30
# Long lectures: stream the decode in blocks so memory stays flat (about 4 MB per block).
BLOCK_SAMPLES = 1_000_000
# Cleaned audio stays a 16 kHz mono WAV for short recordings. Longer ones use AAC in an
# .m4a container so a full lecture does not turn into hundreds of MB on a small disk.
CLEAN_WAV_MAX_SEC = 900


def decode_timeout(duration_sec: float | None) -> int:
    """Generous ffmpeg timeout that grows with the recording length."""
    if not duration_sec or duration_sec <= 0:
        return 120
    return int(max(120, 60 + duration_sec * 0.5))
# Frames for the energy proxy.
FRAME_MS = 30
HOP_MS = 15


class DecodeError(Exception):
    def __init__(self, message: str = "The audio file could not be decoded."):
        self.message = message
        super().__init__(message)


def _run(args: list[str], timeout: int = FFMPEG_TIMEOUT, raw_out: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        check=False,
        capture_output=True,
        timeout=timeout,
        text=not raw_out,
    )


def probe_duration_sec(path: Path) -> float:
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )
    if result.returncode != 0:
        raise DecodeError("The audio file could not be decoded.")
    try:
        duration = float((result.stdout or "").strip())
    except ValueError:
        # Browser recordings (Chrome WebM) carry no duration in the header: ffprobe prints N/A.
        return duration_by_decoding(path)
    if not math.isfinite(duration) or duration <= 0:
        return duration_by_decoding(path)
    return duration


def duration_by_decoding(path: Path) -> float:
    """Measure duration by decoding to the end. Slower, but works when the header has none."""
    total = 0
    for block in iter_pcm16_blocks(path):
        total += block.size
    if total == 0:
        raise DecodeError("The audio file has no usable duration.")
    return total / SAMPLE_RATE


def iter_pcm16_blocks(path: Path, duration_sec: float | None = None) -> Iterator[np.ndarray]:
    """Yield int16 mono 16 kHz blocks from ffmpeg without holding the whole file in memory."""
    timeout = decode_timeout(duration_sec)
    try:
        proc = subprocess.Popen(
            [
                "ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE),
                "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise DecodeError("The audio file could not be decoded.") from exc
    timed_out = threading.Event()

    def _kill() -> None:
        timed_out.set()
        proc.kill()

    timer = threading.Timer(timeout, _kill)
    timer.start()
    produced = 0
    try:
        want = BLOCK_SAMPLES * 2
        while True:
            raw = proc.stdout.read(want)
            if not raw:
                break
            if len(raw) % 2:
                raw += proc.stdout.read(1)
            produced += len(raw)
            yield np.frombuffer(raw, dtype=np.int16)
    finally:
        timer.cancel()
        if proc.stdout:
            proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    if timed_out.is_set():
        raise DecodeError("Decoding the audio file timed out.")
    if proc.returncode != 0 or produced == 0:
        raise DecodeError(
            "The audio file contained no samples." if proc.returncode == 0 else "The audio file could not be decoded."
        )


def verify_decodable(path: Path, duration_sec: float | None = None) -> None:
    """Raise DecodeError unless ffmpeg can decode real samples. Memory use stays flat."""
    for _ in iter_pcm16_blocks(path, duration_sec):
        pass


def decode_pcm16_mono(path: Path) -> np.ndarray:
    """Return float32 samples in [-1, 1] at 16 kHz mono. Loads everything: short files only."""
    blocks = list(iter_pcm16_blocks(path))
    if not blocks:
        raise DecodeError("The audio file contained no samples.")
    samples = np.concatenate(blocks)
    if samples.size == 0:
        raise DecodeError("The audio file contained no samples.")
    return samples.astype(np.float32) / 32768.0


def _frame_rms(samples: np.ndarray) -> np.ndarray:
    frame = int(SAMPLE_RATE * FRAME_MS / 1000)
    hop = int(SAMPLE_RATE * HOP_MS / 1000)
    if samples.size < frame:
        rms = float(np.sqrt(np.mean(samples**2) + 1e-12))
        return np.array([rms], dtype=np.float32)
    windows = np.lib.stride_tricks.sliding_window_view(samples, frame)[::hop]
    values = np.sqrt(np.mean(windows.astype(np.float32) ** 2, axis=1) + 1e-12)
    return values.astype(np.float32)


class _StreamStats:
    """Accumulate frame RMS values and clipping counts block by block."""

    def __init__(self) -> None:
        self.frame = int(SAMPLE_RATE * FRAME_MS / 1000)
        self.hop = int(SAMPLE_RATE * HOP_MS / 1000)
        self._tail = np.zeros(0, dtype=np.float32)
        self._rms: list[np.ndarray] = []
        self.total = 0
        self.clipped = 0

    def feed(self, block_i16: np.ndarray) -> None:
        samples = block_i16.astype(np.float32) / 32768.0
        self.total += samples.size
        self.clipped += int(np.count_nonzero(np.abs(samples) >= 0.99))
        buf = np.concatenate([self._tail, samples]) if self._tail.size else samples
        if buf.size < self.frame:
            self._tail = buf
            return
        count = (buf.size - self.frame) // self.hop + 1
        windows = np.lib.stride_tricks.sliding_window_view(buf, self.frame)[::self.hop][:count]
        self._rms.append(np.sqrt(np.mean(windows**2, axis=1) + 1e-12).astype(np.float32))
        self._tail = buf[count * self.hop:].copy()

    def rms(self) -> np.ndarray:
        if self._rms:
            return np.concatenate(self._rms)
        if self._tail.size:
            return np.array([float(np.sqrt(np.mean(self._tail**2) + 1e-12))], dtype=np.float32)
        return np.zeros(1, dtype=np.float32)


def _db(rms: np.ndarray | float) -> np.ndarray | float:
    return 20.0 * np.log10(np.maximum(rms, 1e-8))


@dataclass
class IntrinsicQuality:
    speech_ratio: float
    noise_level_db: float
    clipping_ratio: float
    coverage_sec: float
    flags: list[str]
    intrinsic_score: float


def _intrinsic_from(rms: np.ndarray, clipping_ratio: float, duration_sec: float) -> IntrinsicQuality:
    frame_db = _db(rms)
    noise_level_db = float(np.percentile(frame_db, 20))
    speech_threshold = noise_level_db + 8.0
    speech_ratio = float(np.mean(frame_db >= speech_threshold))

    flags: list[str] = []
    if noise_level_db > -30:
        flags.append("noisy")
    if clipping_ratio >= 0.01:
        flags.append("clipping")
    if speech_ratio < 0.40:
        flags.append("low_speech")

    # Map a quieter floor (more negative dB) to a higher score.
    # -60 dB -> 1, -20 dB -> 0.
    noise_score = float(np.clip((-noise_level_db - 20.0) / 40.0, 0.0, 1.0))
    clip_score = float(np.clip(1.0 - clipping_ratio / 0.05, 0.0, 1.0))
    intrinsic = (
        0.40 * speech_ratio
        + 0.30 * noise_score
        + 0.20 * clip_score
        + 0.10 * 1.0  # placeholder; coverage weight applied in rank_set
    )
    return IntrinsicQuality(
        speech_ratio=round(speech_ratio, 4),
        noise_level_db=round(noise_level_db, 1),
        clipping_ratio=round(clipping_ratio, 4),
        coverage_sec=round(float(duration_sec), 1),
        flags=flags,
        intrinsic_score=intrinsic,
    )


def measure_intrinsic(samples: np.ndarray, duration_sec: float) -> IntrinsicQuality:
    rms = _frame_rms(samples)
    clipping_ratio = float(np.mean(np.abs(samples) >= 0.99))
    return _intrinsic_from(rms, clipping_ratio, duration_sec)


def measure_file(path: Path, duration_sec: float) -> IntrinsicQuality:
    """Same measurements as measure_intrinsic, streamed so a long lecture needs little memory."""
    stats = _StreamStats()
    for block in iter_pcm16_blocks(path, duration_sec):
        stats.feed(block)
    if stats.total == 0:
        raise DecodeError("The audio file contained no samples.")
    return _intrinsic_from(stats.rms(), stats.clipped / stats.total, duration_sec)


def rank_set(
    items: list[tuple[str, IntrinsicQuality]],
) -> dict[str, dict]:
    """Apply relative-duration coverage and produce contract quality objects.

    items: list of (recording_id, intrinsic)
    """
    if not items:
        return {}
    max_cov = max(item.coverage_sec for _, item in items) or 1.0
    qualities: dict[str, dict] = {}
    for rec_id, intrinsic in items:
        coverage_score = float(np.clip(intrinsic.coverage_sec / max_cov, 0.0, 1.0))
        # Replace the 0.10 placeholder with real coverage, keep other weights.
        score = (intrinsic.intrinsic_score - 0.10) + 0.10 * coverage_score
        flags = list(intrinsic.flags)
        if intrinsic.coverage_sec < 0.75 * max_cov:
            flags.append("possibly_incomplete")
        if len(flags) >= 2 or score < 0.35:
            if "suspect" not in flags:
                flags.append("suspect")
        qualities[rec_id] = {
            "score": round(float(np.clip(score, 0.0, 1.0)), 2),
            "speechRatio": intrinsic.speech_ratio,
            "noiseLevelDb": intrinsic.noise_level_db,
            "clippingRatio": intrinsic.clipping_ratio,
            "coverageSec": intrinsic.coverage_sec,
            "flags": flags,
        }
    return qualities


def choose_auto(qualities: dict[str, dict], rec_order: list[str]) -> str:
    def key(rec_id: str):
        q = qualities[rec_id]
        # Higher score wins. Ties: earlier upload (stable).
        return (-q["score"], rec_order.index(rec_id))

    return min(rec_order, key=key)


def auto_explanation(quality: dict) -> str:
    bits = ["Highest heuristic score"]
    if quality.get("flags"):
        bits.append("some quality flags were set")
    else:
        bits.append("less estimated background noise and longest coverage")
    return (
        bits[0]
        + ": "
        + bits[1]
        + ". Heuristic only, please listen and override if wrong."
    )


def manual_explanation() -> str:
    return (
        "This recording was chosen by a class member. "
        "Heuristic scores are a guide only, please listen and override if wrong."
    )


def basic_cleanup(src: Path, dest: Path, duration_sec: float | None = None) -> bool:
    """Apply basic noise reduction. Returns True if a cleaned file was written.

    This is not lecturer-voice isolation. The original file is left untouched.
    A recording longer than CLEAN_WAV_MAX_SEC is written as AAC (.m4a) instead of WAV.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    timeout = decode_timeout(duration_sec)
    codec_args = (
        ["-c:a", "aac", "-b:a", "32k"] if dest.suffix.lower() == ".m4a" else []
    )
    # Prefer FFT denoise + a gentle high-pass. Fall back if a filter is missing.
    filters = [
        "highpass=f=80,afftdn=nr=12:nf=-25",
        "highpass=f=80,anlmdn",
        "highpass=f=80",
    ]
    for filt in filters:
        try:
            result = _run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(src),
                    "-af",
                    filt,
                    "-ac",
                    "1",
                    "-ar",
                    str(SAMPLE_RATE),
                    *codec_args,
                    str(dest),
                ],
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            if dest.exists():
                dest.unlink()
            # A timeout means this machine is too slow for this file; do not burn two more attempts.
            break
        if result.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
            return True
        if dest.exists():
            dest.unlink()
    log.warning("basic cleanup skipped; no working ffmpeg filter or it timed out")
    return False


def split_for_transcription(
    src: Path, workdir: Path, chunk_sec: int, duration_sec: float | None = None
) -> list[tuple[Path, float]]:
    """Cut audio into mono 16 kHz Opus pieces of about chunk_sec seconds.

    Returns (piece path, start offset in seconds). Pieces are small (24 kbps is about
    10.8 MB per hour), far below the transcription service's file size limit.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    pattern = str(workdir / "piece_%04d.ogg")
    result = _run(
        [
            "ffmpeg", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "libopus", "-b:a", "24k", "-application", "voip",
            "-f", "segment", "-segment_time", str(int(chunk_sec)), "-reset_timestamps", "1",
            pattern,
        ],
        timeout=decode_timeout(duration_sec),
    )
    pieces = sorted(workdir.glob("piece_*.ogg"))
    if result.returncode != 0 or not pieces:
        raise DecodeError("The audio could not be split for transcription.")
    return [(path, float(index * int(chunk_sec))) for index, path in enumerate(pieces)]
