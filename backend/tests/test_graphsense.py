"""GraphSense: validation, the description, and the sound itself."""

import io
import wave

import numpy as np
import pytest

from app import graphsense as gs


def pts(pairs):
    return [{"x": x, "y": y} for x, y in pairs]


def decode(points):
    data, seconds = gs.render_wav(points)
    with wave.open(io.BytesIO(data)) as w:
        assert w.getnchannels() == 2 and w.getsampwidth() == 2 and w.getframerate() == gs.SAMPLE_RATE
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float) / 32768.0
    return raw.reshape(-1, 2), seconds


def window_at(stereo, t, width=0.2):
    start = int(t * gs.SAMPLE_RATE)
    return stereo[start : start + int(width * gs.SAMPLE_RATE)]


def peak_hz(mono):
    spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
    return np.fft.rfftfreq(len(mono), 1 / gs.SAMPLE_RATE)[int(np.argmax(spectrum))]


def sweep_time(fraction):
    return gs.LEAD_SEC + 0.35 + (gs.SWEEP_SEC - 0.7) * fraction


RISING = pts([(0, 1), (1, 2), (2, 3), (3, 4), (4, 5)])
PARABOLA = pts([(x, x * x - 4) for x in range(-3, 4)])


def test_points_are_validated_and_sorted():
    assert [p["x"] for p in gs.clean_points([[3, 1], [1, 2], [2, 5]])] == [1, 2, 3]
    assert len(gs.clean_points([{"x": 1, "y": 2}, {"x": 2, "y": 3}])) == 2
    bad = [
        "text", [], [[1, 2]], [[1, 2]] * 201, [[1, 2], [1, 3]], [[1, 2], [2, "3"]], [[1, 2], [2, True]],
        [[1, 2], [2, float("nan")]], [[1, 2], [2, float("inf")]], [[1, 2], [2, 1e12]], [[1, 2], [2]], [[1, 2], None],
        [{"x": 1}, {"x": 2, "y": 3}],
    ]
    for item in bad:
        with pytest.raises(gs.GraphError):
            gs.clean_points(item)


def test_description_is_plain_and_built_from_the_numbers():
    text = gs.describe("Parabola", "time (s)", "height (m)", PARABOLA)
    assert text.startswith("Line graph: Parabola.")
    assert "time (s), from -3 to 3" in text.replace("minus ", "-") or "minus 3 to 3" in text
    assert "lowest" in text and "highest" in text and "crosses zero" in text
    assert "higher pitch means a higher value" in text
    assert "\u2014" not in text and "\u2013" not in text


def test_description_says_rising_flat_and_changes_of_direction():
    assert "rises" in gs.describe("R", "x", "y", RISING).lower()
    flat = gs.describe("F", "x", "y", pts([(0, 5), (1, 5), (2, 5)]))
    assert "flat" in flat.lower() or "constant" in flat.lower()
    zig = gs.describe("Z", "x", "y", pts([(i, 10 if i % 2 else -10) for i in range(9)]))
    assert "direction" in zig.lower()


def test_description_is_deterministic():
    assert gs.describe("A", "x", "y", PARABOLA) == gs.describe("A", "x", "y", PARABOLA)


def test_unlabelled_axes_still_read_well():
    text = gs.describe("Only a title", "", "", RISING)
    assert "horizontal axis" in text and "vertical axis" in text


def test_sound_format_length_and_determinism():
    stereo, seconds = decode(RISING)
    assert abs(seconds - len(stereo) / gs.SAMPLE_RATE) < 0.01
    assert abs(seconds - (gs.LEAD_SEC + gs.SWEEP_SEC + gs.TAIL_SEC)) < 1.2
    assert np.max(np.abs(stereo)) <= 1.0 and np.max(np.abs(stereo)) > 0.2
    assert gs.render_wav(RISING)[0] == gs.render_wav(RISING)[0]


def test_pitch_follows_the_data():
    stereo, _ = decode(RISING)
    early = peak_hz(window_at(stereo, sweep_time(0.1)).mean(axis=1))
    late = peak_hz(window_at(stereo, sweep_time(0.9)).mean(axis=1))
    assert 200 < early < 330
    assert 650 < late < 900
    falling, _ = decode(pts([(x, 5 - y) for x, y in [(p["x"], p["y"]) for p in RISING]]))
    assert peak_hz(window_at(falling, sweep_time(0.1)).mean(axis=1)) > peak_hz(window_at(falling, sweep_time(0.9)).mean(axis=1))


def test_sound_moves_from_left_to_right():
    stereo, _ = decode(RISING)
    left_early = np.sqrt((window_at(stereo, sweep_time(0.1))[:, 0] ** 2).mean())
    right_early = np.sqrt((window_at(stereo, sweep_time(0.1))[:, 1] ** 2).mean())
    left_late = np.sqrt((window_at(stereo, sweep_time(0.9))[:, 0] ** 2).mean())
    right_late = np.sqrt((window_at(stereo, sweep_time(0.9))[:, 1] ** 2).mean())
    assert left_early > right_early * 2
    assert right_late > left_late * 2


def test_zero_crossings_get_a_high_tick():
    cross, _ = decode(pts([(0, -2), (1, -1), (2, 1), (3, 2)]))
    none, _ = decode(pts([(0, 1), (1, 2), (2, 3), (3, 4)]))

    def band_energy(stereo, centre_fraction):
        mono = window_at(stereo, sweep_time(centre_fraction) - 0.05, 0.2).mean(axis=1)
        spec = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
        freqs = np.fft.rfftfreq(len(mono), 1 / gs.SAMPLE_RATE)
        return spec[(freqs > 1700) & (freqs < 1900)].sum()

    # The line passes zero halfway along, so the tick sits halfway through the sweep.
    assert band_energy(cross, 0.5) > band_energy(none, 0.5) * 5
    # And not at the start, where nothing happens.
    assert band_energy(cross, 0.1) < band_energy(cross, 0.5) / 3


def test_negative_values_and_huge_ranges_do_not_break_the_sound():
    stereo, _ = decode(pts([(-1e9, -1e9), (0, 0), (1e9, 1e9)]))
    assert np.isfinite(stereo).all() and np.max(np.abs(stereo)) <= 1.0
    stereo, _ = decode(pts([(0, 0), (1, 0)]))
    assert np.isfinite(stereo).all()
