"""GraphSense: turn a graph into sound and a short spoken-style description.

Pitch follows the line (low values low, high values high), the sound moves from the left ear
to the right ear as the line goes from left to right, a low tick marks the start, a double tick
marks the end, a high tick marks each place the line crosses zero, and a lower tock marks where
the vertical axis (x = 0) is passed. The description is plain text that a screen reader can read,
built from the numbers only.

The graph comes from numbers a person typed or pasted. Reading a graph out of a photo is planned.
"""

from __future__ import annotations

import io
import math
import wave

import numpy as np

MIN_POINTS = 2
MAX_POINTS = 200
MAX_ABS = 1e9
SAMPLE_RATE = 16000
SWEEP_SEC = 8.0
LEAD_SEC = 0.35
TAIL_SEC = 0.5
LOW_HZ = 220.0
OCTAVES = 2.0
Y_ZERO_TICK_HZ = 1800.0
X_ZERO_TOCK_HZ = 640.0
START_TICK_HZ = 330.0


class GraphError(ValueError):
    """Bad graph input, with a message that is safe to show to a student."""


def clean_points(raw) -> list[dict]:
    """Accept [{x, y}] or [[x, y]], return points sorted by x with finite numbers."""
    if not isinstance(raw, list):
        raise GraphError("Send the graph points as a list.")
    if len(raw) < MIN_POINTS:
        raise GraphError(f"A graph needs at least {MIN_POINTS} points.")
    if len(raw) > MAX_POINTS:
        raise GraphError(f"A graph can have at most {MAX_POINTS} points.")
    points: list[dict] = []
    for index, item in enumerate(raw, start=1):
        if isinstance(item, dict):
            x, y = item.get("x"), item.get("y")
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            x, y = item
        else:
            raise GraphError(f"Point {index} needs an x and a y value.")
        values = []
        for name, value in (("x", x), ("y", y)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise GraphError(f"Point {index}: {name} must be a number.")
            number = float(value)
            if not math.isfinite(number) or abs(number) > MAX_ABS:
                raise GraphError(f"Point {index}: {name} is out of range.")
            values.append(round(number, 6))
        points.append({"x": values[0], "y": values[1]})
    points.sort(key=lambda p: p["x"])
    for before, after in zip(points, points[1:]):
        if before["x"] == after["x"]:
            raise GraphError(f"Two points have the same x value ({_num(before['x'])}). Each x can appear once.")
    return points


def _num(value: float) -> str:
    """A number as a person would say it: no exponent, no trailing zeros."""
    if value == 0:
        return "0"
    magnitude = abs(value)
    if magnitude >= 1000:
        text = f"{value:,.0f}" if magnitude >= 10000 or float(value).is_integer() else f"{value:,.1f}"
    elif magnitude >= 1:
        text = f"{value:.2f}".rstrip("0").rstrip(".")
    elif magnitude >= 0.001:
        text = f"{value:.4f}".rstrip("0").rstrip(".")
    else:
        text = f"{value:.2e}"
    return text.replace("-", "minus ") if text.startswith("-") else text


def _say_list(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _turning_points(points: list[dict]) -> list[dict]:
    """Start, every real change of direction, and end. Wiggles under 5% of the range are ignored."""
    ys = [p["y"] for p in points]
    span = max(ys) - min(ys)
    if span == 0:
        return [points[0], points[-1]]
    tol = span * 0.05
    extremes = [points[0]]
    direction = 0
    candidate = points[0]
    for point in points[1:]:
        if direction >= 0 and point["y"] > candidate["y"]:
            candidate = point
            if direction == 0 and point["y"] - extremes[-1]["y"] > tol:
                direction = 1
        elif direction <= 0 and point["y"] < candidate["y"]:
            candidate = point
            if direction == 0 and extremes[-1]["y"] - point["y"] > tol:
                direction = -1
        elif direction == 1 and candidate["y"] - point["y"] > tol:
            extremes.append(candidate)
            direction, candidate = -1, point
        elif direction == -1 and point["y"] - candidate["y"] > tol:
            extremes.append(candidate)
            direction, candidate = 1, point
    if extremes[-1] is not candidate:
        extremes.append(candidate)
    if extremes[-1] is not points[-1] and (abs(points[-1]["y"] - extremes[-1]["y"]) > tol or len(extremes) == 1):
        extremes.append(points[-1])
    out: list[dict] = []
    for point in extremes:
        if not out or out[-1]["x"] != point["x"]:
            out.append(point)
    return out


def y_zero_crossings(points: list[dict]) -> list[float]:
    """x positions where the line passes through y = 0, by straight-line steps between points."""
    found: list[float] = []
    for a, b in zip(points, points[1:]):
        if a["y"] == 0:
            if not found or found[-1] != a["x"]:
                found.append(a["x"])
        elif a["y"] * b["y"] < 0:
            found.append(a["x"] + (b["x"] - a["x"]) * (0 - a["y"]) / (b["y"] - a["y"]))
    if points[-1]["y"] == 0 and (not found or found[-1] != points[-1]["x"]):
        found.append(points[-1]["x"])
    return found


def describe(title: str, x_label: str, y_label: str, points: list[dict]) -> str:
    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    xname = x_label or "x"
    yname = y_label or "y"
    parts = [f"Line graph{': ' + title if title else ''}."]
    parts.append(f"The horizontal axis is {xname}, from {_num(min(xs))} to {_num(max(xs))}.")
    parts.append(f"The vertical axis is {yname}, from {_num(min(ys))} to {_num(max(ys))}.")
    if max(ys) == min(ys):
        parts.append(f"The line is flat at {_num(ys[0])}.")
    else:
        parts.append(f"The line starts at {_num(ys[0])} and ends at {_num(ys[-1])}.")
        turns = _turning_points(points)
        moves = []
        for a, b in zip(turns, turns[1:]):
            verb = "rises" if b["y"] > a["y"] else "falls"
            moves.append(f"{verb} from {_num(a['y'])} to {_num(b['y'])} between {xname} {_num(a['x'])} and {_num(b['x'])}")
        if len(moves) <= 6:
            if len(moves) == 1:
                parts.append(f"It {moves[0]}.")
            else:
                parts.append("It " + ", then ".join(moves) + ".")
        else:
            parts.append(f"It changes direction {len(moves) - 1} times.")
        hi = max(points, key=lambda p: p["y"])
        lo = min(points, key=lambda p: p["y"])
        parts.append(f"The highest value is {_num(hi['y'])} at {xname} {_num(hi['x'])}, and the lowest is {_num(lo['y'])} at {xname} {_num(lo['x'])}.")
    crossings = y_zero_crossings(points)
    if min(ys) < 0 < max(ys) or crossings:
        if crossings:
            shown = _say_list([_num(round(c, 3)) for c in crossings[:3]])
            more = f", and {len(crossings) - 3} more places" if len(crossings) > 3 else ""
            parts.append(f"The line crosses zero at {xname} {shown}{more}.")
    if min(xs) < 0 < max(xs):
        parts.append("The graph passes the vertical axis, where the sound makes a low tock.")
    parts.append("In the sound, a higher pitch means a higher value, and the sound moves from left to right.")
    return " ".join(parts)


def _tick(freq: float, ms: float = 14.0, gain: float = 0.5) -> np.ndarray:
    n = int(SAMPLE_RATE * ms / 1000.0)
    t = np.arange(n) / SAMPLE_RATE
    return gain * np.sin(2 * np.pi * freq * t) * np.exp(-t / (ms / 1000.0 / 3.0))


def _add(buffer: np.ndarray, at_sec: float, clip: np.ndarray, pan: float) -> None:
    start = int(at_sec * SAMPLE_RATE)
    end = min(len(buffer), start + len(clip))
    if start >= len(buffer) or end <= start:
        return
    theta = (pan + 1.0) * math.pi / 4.0
    seg = clip[: end - start]
    buffer[start:end, 0] += seg * math.cos(theta)
    buffer[start:end, 1] += seg * math.sin(theta)


def render_wav(points: list[dict]) -> tuple[bytes, float]:
    """Stereo 16-bit WAV of the graph and its length in seconds. The same points always give the same sound."""
    xs = np.array([p["x"] for p in points], dtype=float)
    ys = np.array([p["y"] for p in points], dtype=float)
    total_sec = LEAD_SEC + SWEEP_SEC + TAIL_SEC
    out = np.zeros((int(total_sec * SAMPLE_RATE), 2), dtype=float)
    n_sweep = int(SWEEP_SEC * SAMPLE_RATE)
    progress = np.arange(n_sweep) / n_sweep
    x_t = xs[0] + progress * (xs[-1] - xs[0])
    y_t = np.interp(x_t, xs, ys)
    span = ys.max() - ys.min()
    level = np.full(n_sweep, 0.5) if span == 0 else (y_t - ys.min()) / span
    freq = LOW_HZ * 2.0 ** (OCTAVES * level)
    phase = 2 * np.pi * np.cumsum(freq) / SAMPLE_RATE
    tone = 0.62 * np.sin(phase) + 0.14 * np.sin(2 * phase)
    fade = int(0.02 * SAMPLE_RATE)
    envelope = np.ones(n_sweep)
    envelope[:fade] = np.linspace(0, 1, fade)
    envelope[-fade:] = np.linspace(1, 0, fade)
    tone *= envelope * 0.7
    pan = -0.75 + 1.5 * progress
    theta = (pan + 1.0) * math.pi / 4.0
    lead = int(LEAD_SEC * SAMPLE_RATE)
    out[lead : lead + n_sweep, 0] += tone * np.cos(theta)
    out[lead : lead + n_sweep, 1] += tone * np.sin(theta)

    def at_x(value: float) -> float:
        return LEAD_SEC + (value - xs[0]) / (xs[-1] - xs[0]) * SWEEP_SEC

    def pan_for(value: float) -> float:
        return -0.75 + 1.5 * (value - xs[0]) / (xs[-1] - xs[0])

    _add(out, 0.05, _tick(START_TICK_HZ, 40, 0.6), -0.75)
    for crossing in y_zero_crossings(points):
        _add(out, at_x(crossing), _tick(Y_ZERO_TICK_HZ), pan_for(crossing))
    if xs[0] < 0 < xs[-1]:
        _add(out, at_x(0.0), _tick(X_ZERO_TOCK_HZ, 30, 0.55), pan_for(0.0))
    end_at = LEAD_SEC + SWEEP_SEC + 0.08
    _add(out, end_at, _tick(START_TICK_HZ, 40, 0.6), 0.75)
    _add(out, end_at + 0.16, _tick(START_TICK_HZ, 40, 0.6), 0.75)
    peak = float(np.abs(out).max())
    if peak > 0:
        out *= 0.8 / peak
    pcm = (np.clip(out, -1, 1) * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue(), round(total_sec, 2)
