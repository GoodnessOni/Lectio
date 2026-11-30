"""Full-length lecture support: no duration cap, chunked resumable upload, streamed analysis,
and long-recording transcription and note generation (against a mocked Groq transport)."""

import json

import httpx
import numpy as np
import pytest

from app import audio, provider as provider_mod
from app.provider import GroqProvider
from tests.audio_gen import write_wav
from tests.conftest import auth_headers, create_class, make_lecture, upload_recording


def _setup(client):
    created = create_class(client)
    lecture = make_lecture(client, created["inviteToken"], created["id"])
    return created["inviteToken"], created, lecture


def _start(client, token, lecture_id, path, size=None, name=None):
    return client.post(
        f"/v1/lectures/{lecture_id}/uploads",
        headers=auth_headers(token),
        json={"uploadedBy": "Goodness", "fileName": name or path.name, "sizeBytes": size or path.stat().st_size},
    )


def _put(client, token, upload_id, offset, data):
    return client.put(
        f"/v1/uploads/{upload_id}",
        params={"offset": offset},
        headers={**auth_headers(token), "Content-Type": "application/octet-stream"},
        content=data,
    )


# ---- no duration cap ----

def test_default_settings_have_no_duration_cap(tmp_settings):
    assert tmp_settings.max_duration_sec == 0
    assert tmp_settings.max_upload_bytes >= 100 * 1024 * 1024


def test_recording_longer_than_three_minutes_is_accepted(client, tmp_path):
    token, _, lecture = _setup(client)
    long_file = write_wav(tmp_path / "long.wav", duration=200.0, kind="clean")
    response = upload_recording(client, token, lecture["id"], long_file)
    assert response.status_code == 201, response.text
    assert response.json()["recording"]["durationSec"] > 180


def test_optional_duration_cap_still_works_when_configured(client, tmp_settings, tmp_path):
    object.__setattr__(tmp_settings, "max_duration_sec", 1)
    object.__setattr__(tmp_settings, "duration_tolerance_sec", 0.05)
    token, _, lecture = _setup(client)
    long_file = write_wav(tmp_path / "long.wav", duration=2.0, kind="clean")
    response = upload_recording(client, token, lecture["id"], long_file)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "duration_too_long"


def test_photo_cap_is_separate_from_audio_cap(client, tmp_settings, tmp_path):
    from tests.audio_gen import write_png

    object.__setattr__(tmp_settings, "max_photo_bytes", 50)
    token, _, lecture = _setup(client)
    photo = write_png(tmp_path / "board.png")
    with photo.open("rb") as handle:
        response = client.post(
            f"/v1/lectures/{lecture['id']}/photos",
            headers=auth_headers(token),
            files={"file": ("board.png", handle, "image/png")},
            data={"timestampSec": "5400"},  # 90 minutes in: no timestamp cap
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "file_too_large"


def test_photo_timestamp_beyond_three_minutes_is_accepted(client, tmp_path):
    from tests.audio_gen import write_png

    token, _, lecture = _setup(client)
    photo = write_png(tmp_path / "board.png")
    with photo.open("rb") as handle:
        response = client.post(
            f"/v1/lectures/{lecture['id']}/photos",
            headers=auth_headers(token),
            files={"file": ("board.png", handle, "image/png")},
            data={"timestampSec": "5400"},
        )
    assert response.status_code == 201, response.text
    assert response.json()["photo"]["timestampSec"] == 5400


# ---- chunked, resumable upload ----

def test_chunked_upload_end_to_end(client, tmp_settings, audio_dir):
    object.__setattr__(tmp_settings, "max_chunk_bytes", 20000)
    token, _, lecture = _setup(client)
    path = audio_dir["clean"]
    data = path.read_bytes()
    started = _start(client, token, lecture["id"], path)
    assert started.status_code == 201, started.text
    upload = started.json()["upload"]
    assert upload["receivedBytes"] == 0 and upload["chunkBytes"] == 20000
    offset = 0
    while offset < len(data):
        piece = data[offset : offset + 20000]
        response = _put(client, token, upload["id"], offset, piece)
        assert response.status_code == 200, response.text
        offset += len(piece)
        assert response.json()["upload"]["receivedBytes"] == offset
    done = client.post(f"/v1/uploads/{upload['id']}/complete", headers=auth_headers(token))
    assert done.status_code == 201, done.text
    rec = done.json()["recording"]
    assert rec["uploadedBy"] == "Goodness" and rec["mimeType"] == "audio/wav"
    assert rec["sizeBytes"] == len(data)
    # The session is gone and the part file was consumed.
    assert client.get(f"/v1/uploads/{upload['id']}", headers=auth_headers(token)).status_code == 404
    assert not list((tmp_settings.data_dir / "uploads").glob("upl_*"))


def test_upload_can_resume_after_interruption(client, tmp_settings, audio_dir):
    object.__setattr__(tmp_settings, "max_chunk_bytes", 20000)
    token, _, lecture = _setup(client)
    path = audio_dir["clean"]
    data = path.read_bytes()
    upload = _start(client, token, lecture["id"], path).json()["upload"]
    assert _put(client, token, upload["id"], 0, data[:20000]).status_code == 200
    # Client lost track and retries the first chunk: told exactly where to resume.
    stale = _put(client, token, upload["id"], 0, data[:20000])
    assert stale.status_code == 409
    err = stale.json()["error"]
    assert err["code"] == "upload_offset_mismatch" and err["details"]["receivedBytes"] == 20000
    # A fresh client asks for status and carries on.
    status = client.get(f"/v1/uploads/{upload['id']}", headers=auth_headers(token)).json()["upload"]
    assert status["receivedBytes"] == 20000
    offset = status["receivedBytes"]
    while offset < len(data):
        piece = data[offset : offset + 20000]
        assert _put(client, token, upload["id"], offset, piece).status_code == 200
        offset += len(piece)
    assert client.post(f"/v1/uploads/{upload['id']}/complete", headers=auth_headers(token)).status_code == 201


def test_complete_before_all_bytes_arrive_is_rejected(client, tmp_settings, audio_dir):
    token, _, lecture = _setup(client)
    path = audio_dir["clean"]
    upload = _start(client, token, lecture["id"], path).json()["upload"]
    _put(client, token, upload["id"], 0, path.read_bytes()[:1000])
    response = client.post(f"/v1/uploads/{upload['id']}/complete", headers=auth_headers(token))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "upload_incomplete"


def test_oversize_chunk_is_rolled_back(client, tmp_settings, audio_dir):
    object.__setattr__(tmp_settings, "max_chunk_bytes", 1000)
    token, _, lecture = _setup(client)
    path = audio_dir["clean"]
    data = path.read_bytes()
    upload = _start(client, token, lecture["id"], path).json()["upload"]
    assert _put(client, token, upload["id"], 0, data[:1000]).status_code == 200
    too_big = _put(client, token, upload["id"], 1000, data[1000:3000])
    assert too_big.status_code == 400 and too_big.json()["error"]["code"] == "file_too_large"
    status = client.get(f"/v1/uploads/{upload['id']}", headers=auth_headers(token)).json()["upload"]
    assert status["receivedBytes"] == 1000


def test_chunks_cannot_exceed_declared_size(client, tmp_settings, audio_dir):
    token, _, lecture = _setup(client)
    path = audio_dir["clean"]
    upload = _start(client, token, lecture["id"], path, size=500).json()["upload"]
    response = _put(client, token, upload["id"], 0, b"x" * 600)
    assert response.status_code == 400
    assert client.get(f"/v1/uploads/{upload['id']}", headers=auth_headers(token)).json()["upload"]["receivedBytes"] == 0


def test_declared_size_over_cap_is_rejected_up_front(client, tmp_settings, audio_dir):
    object.__setattr__(tmp_settings, "max_upload_bytes", 5000)
    token, _, lecture = _setup(client)
    response = _start(client, token, lecture["id"], audio_dir["clean"], size=5001)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "file_too_large"
    bad = client.post(
        f"/v1/lectures/{lecture['id']}/uploads", headers=auth_headers(token),
        json={"uploadedBy": "G", "fileName": "a.wav", "sizeBytes": "big"},
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_request"


def test_chunked_upload_with_non_audio_bytes_is_rejected_and_cleaned_up(client, tmp_settings):
    token, _, lecture = _setup(client)
    junk = b"this is definitely not audio data at all" * 10
    upload = client.post(
        f"/v1/lectures/{lecture['id']}/uploads", headers=auth_headers(token),
        json={"uploadedBy": "G", "fileName": "a.mp3", "sizeBytes": len(junk)},
    ).json()["upload"]
    assert _put(client, token, upload["id"], 0, junk).status_code == 200
    done = client.post(f"/v1/uploads/{upload['id']}/complete", headers=auth_headers(token))
    assert done.status_code == 400 and done.json()["error"]["code"] == "unsupported_type"
    assert not list((tmp_settings.data_dir / "uploads").glob("upl_*"))


def test_upload_sessions_are_scoped_to_their_class(client, audio_dir):
    token, _, lecture = _setup(client)
    other = create_class(client, name="Someone else")
    upload = _start(client, token, lecture["id"], audio_dir["clean"]).json()["upload"]
    stranger = other["inviteToken"]
    assert client.get(f"/v1/uploads/{upload['id']}", headers=auth_headers(stranger)).status_code == 404
    assert _put(client, stranger, upload["id"], 0, b"abc").status_code == 404
    assert client.post(f"/v1/uploads/{upload['id']}/complete", headers=auth_headers(stranger)).status_code == 404
    assert client.get(f"/v1/uploads/{upload['id']}").status_code == 401
    # Path-like ids never reach the filesystem.
    assert client.get("/v1/uploads/..%2F..%2Fetc", headers=auth_headers(token)).status_code == 404


def test_cancelled_upload_is_removed_and_more_than_three_recordings_are_allowed(client, tmp_settings, audio_dir):
    token, _, lecture = _setup(client)
    upload = _start(client, token, lecture["id"], audio_dir["clean"]).json()["upload"]
    assert client.delete(f"/v1/uploads/{upload['id']}", headers=auth_headers(token)).status_code == 204
    assert client.get(f"/v1/uploads/{upload['id']}", headers=auth_headers(token)).status_code == 404
    for _ in range(4):
        assert upload_recording(client, token, lecture["id"], audio_dir["clean"]).status_code == 201
    assert _start(client, token, lecture["id"], audio_dir["clean"]).status_code == 201


def test_expired_sessions_are_purged(tmp_settings, tmp_path):
    from app.uploads import UploadStore

    store = UploadStore(tmp_path / "u", ttl_sec=-1)
    session = store.create("cls_a", "lec_a", "G", "a.wav", 10)
    assert store.get(session.id) is not None
    assert store.purge_expired() == 1
    assert store.get(session.id) is None


# ---- streamed analysis ----

@pytest.mark.parametrize("kind", ["clean", "noisy", "clipped"])
def test_streamed_measurement_matches_in_memory(tmp_path, monkeypatch, kind):
    path = write_wav(tmp_path / f"{kind}.wav", duration=3.3, kind=kind)
    samples = audio.decode_pcm16_mono(path)
    expected = audio.measure_intrinsic(samples, 3.3)
    # Tiny blocks force frames to straddle block boundaries.
    monkeypatch.setattr(audio, "BLOCK_SAMPLES", 7001)
    streamed = audio.measure_file(path, 3.3)
    assert streamed.speech_ratio == pytest.approx(expected.speech_ratio, abs=0.01)
    assert streamed.noise_level_db == pytest.approx(expected.noise_level_db, abs=0.2)
    assert streamed.clipping_ratio == pytest.approx(expected.clipping_ratio, abs=0.001)
    assert streamed.flags == expected.flags


def test_streamed_decode_never_holds_more_than_a_block(tmp_path, monkeypatch):
    path = write_wav(tmp_path / "c.wav", duration=3.0, kind="clean")
    monkeypatch.setattr(audio, "BLOCK_SAMPLES", 10000)
    sizes = [block.size for block in audio.iter_pcm16_blocks(path)]
    assert max(sizes) <= 10000 and sum(sizes) == pytest.approx(48000, abs=2000)


def test_undecodable_file_fails_verification(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"RIFF" + b"\x00" * 60)
    with pytest.raises(audio.DecodeError):
        audio.verify_decodable(bad)


def test_long_recording_gets_compact_cleaned_audio(client, provider, tmp_settings, audio_dir, monkeypatch):
    monkeypatch.setattr(audio, "CLEAN_WAV_MAX_SEC", 1)
    token, _, lecture = _setup(client)
    assert upload_recording(client, token, lecture["id"], audio_dir["clean"]).status_code == 201
    job = client.post(f"/v1/lectures/{lecture['id']}/process", headers=auth_headers(token), json={})
    assert job.status_code == 202
    body = client.get(f"/v1/lectures/{lecture['id']}", headers=auth_headers(token)).json()["lecture"]
    assert body["status"] == "ready"
    assert body["cleanup"]["applied"] is True
    media = client.get(body["cleanup"]["cleanedAudioUrl"], headers=auth_headers(token))
    assert media.status_code == 200
    assert media.headers["content-type"].startswith("audio/mp4")


# ---- long transcription and notes through a mocked Groq ----

def _provider(handler, **kw):
    sleeps = []
    prov = GroqProvider(
        api_key="test-key", transcribe_model="m", chat_model="c",
        sleep=sleeps.append,
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler), timeout=5),
        **kw,
    )
    return prov, sleeps


def test_long_recording_is_transcribed_in_pieces_with_correct_timings(tmp_path, monkeypatch):
    path = write_wav(tmp_path / "long.wav", duration=130.0, kind="clean")
    monkeypatch.setattr(provider_mod, "DIRECT_MAX_SEC", 100)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(len(request.content))
        return httpx.Response(200, json={"language": "en", "segments": [
            {"start": 1.0, "end": 2.5, "text": f" piece {len(calls)} line"}]})

    prov, _ = _provider(handler, chunk_sec=60)
    transcript = prov.transcribe(path, "audio/wav")
    assert len(calls) == 3
    assert all(size < 2 * 1024 * 1024 for size in calls)
    starts = [seg["startSec"] for seg in transcript["segments"]]
    assert starts == [1.0, 61.0, 121.0]
    assert [seg["id"] for seg in transcript["segments"]] == ["seg_001", "seg_002", "seg_003"]


def test_short_recording_is_still_sent_whole(tmp_path):
    path = write_wav(tmp_path / "short.wav", duration=3.0, kind="clean")
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"language": "en", "segments": [{"start": 0, "end": 1, "text": "hello"}]})

    prov, _ = _provider(handler)
    prov.transcribe(path, "audio/wav")
    assert len(calls) == 1


def test_rate_limit_is_retried_with_backoff(tmp_path):
    path = write_wav(tmp_path / "s.wav", duration=2.0, kind="clean")
    seen = []

    def handler(request):
        seen.append(1)
        if len(seen) < 3:
            return httpx.Response(429, headers={"retry-after": "3"}, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json={"language": "en", "segments": [{"start": 0, "end": 1, "text": "ok"}]})

    prov, sleeps = _provider(handler)
    assert prov.transcribe(path, "audio/wav")["segments"][0]["text"] == "ok"
    assert sleeps == [3.0, 3.0]


def test_persistent_rate_limit_fails_as_retryable_and_never_leaks_key(tmp_path):
    path = write_wav(tmp_path / "s.wav", duration=2.0, kind="clean")
    prov, sleeps = _provider(lambda r: httpx.Response(429, json={"error": {"message": "test-key limit"}}), max_attempts=2)
    with pytest.raises(provider_mod.ProviderError) as info:
        prov.transcribe(path, "audio/wav")
    assert info.value.retryable is True and info.value.status == 429
    assert "test-key" not in info.value.message
    assert len(sleeps) == 1


def _long_transcript(n=60):
    return {"language": "en", "segments": [
        {"id": f"seg_{i:03d}", "startSec": i * 30.0, "endSec": i * 30.0 + 29, "text": f"Topic {i}. " + "word " * 40}
        for i in range(1, n + 1)]}


def test_long_transcript_is_summarised_in_windows_and_merged():
    transcript = _long_transcript()
    requests = []

    def handler(request):
        body = json.loads(request.content)
        user = body["messages"][1]["content"]
        start = user.index("-----BEGIN TRANSCRIPT-----") + len("-----BEGIN TRANSCRIPT-----")
        end = user.index("-----END TRANSCRIPT-----")
        window = json.loads(user[start:end])
        requests.append(window)
        first, last = window["segments"][0]["id"], window["segments"][-1]["id"]
        assert "part " in user  # the model is told it is one part of a long lecture
        content = {
            "notes": {"sections": [{"id": "note_1", "heading": f"From {first}", "kind": "key_point",
                                    "body": "A point.", "sourceSegmentIds": [first]}], "unsupportedClaims": []},
            "questions": [{"id": "q_1", "prompt": f"About {last}?", "choices": [{"id": "a", "text": "Yes"}, {"id": "b", "text": "No"}],
                           "answerId": "a", "explanation": "Because.", "sourceSegmentIds": [last]}],
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})

    prov, _ = _provider(handler, window_chars=2500)
    result = prov.generate(transcript)
    assert len(requests) > 3
    assert sum(len(w["segments"]) for w in requests) == 60
    ids = [s["id"] for s in result["notes"]["sections"]]
    assert ids == [f"note_{i}" for i in range(1, len(requests) + 1)]
    assert len({q["id"] for q in result["questions"]}) == len(requests)
    valid = {s["id"] for s in transcript["segments"]}
    for section in result["notes"]["sections"]:
        assert set(section["sourceSegmentIds"]) <= valid
    # Sections follow the order of the lecture.
    firsts = [s["sourceSegmentIds"][0] for s in result["notes"]["sections"]]
    assert firsts == sorted(firsts)


def test_short_transcript_uses_a_single_request():
    transcript = _long_transcript(3)
    count = []

    def handler(request):
        count.append(1)
        content = {"notes": {"sections": [{"id": "n", "heading": "H", "kind": "key_point", "body": "b",
                                           "sourceSegmentIds": ["seg_001"]}], "unsupportedClaims": []},
                   "questions": [{"id": f"q_{n}", "prompt": f"Question {n}?", "choices": [{"id": "a", "text": "Yes"}, {"id": "b", "text": "No"}],
                                  "answerId": "a", "explanation": "Because.", "sourceSegmentIds": ["seg_001"]} for n in (1, 2, 3)]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})

    prov, _ = _provider(handler)
    assert len(prov.generate(transcript)["notes"]["sections"]) == 1
    assert len(count) == 1


def test_window_without_citable_notes_does_not_fail_the_lecture():
    transcript = _long_transcript(30)
    calls = []

    def handler(request):
        calls.append(1)
        user = json.loads(request.content)["messages"][1]["content"]
        first = user[user.index('"id": "seg_') + 7 :][:7]
        if len(calls) == 1:
            content = {"notes": {"sections": [], "unsupportedClaims": []}, "questions": []}
        else:
            content = {"notes": {"sections": [{"id": "n", "heading": "H", "kind": "key_point", "body": "b",
                                               "sourceSegmentIds": [first]}], "unsupportedClaims": []}, "questions": []}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})

    prov, _ = _provider(handler, window_chars=2500)
    result = prov.generate(transcript)
    assert len(calls) > 2 and len(result["notes"]["sections"]) == len(calls) - 1


def test_browser_webm_without_a_duration_header_is_accepted(client, tmp_path):
    """Chrome MediaRecorder output has no duration in the header, so ffprobe prints N/A."""
    import subprocess

    path = tmp_path / "browser.webm"
    with path.open("wb") as out:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=5",
             "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "32k", "-f", "webm", "pipe:1"],
            stdout=out, check=True,
        )
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True,
    )
    assert probe.stdout.strip() == "N/A"  # proves the fixture really has no header duration
    token, _, lecture = _setup(client)
    response = upload_recording(client, token, lecture["id"], path)
    assert response.status_code == 201, response.text
    assert response.json()["recording"]["durationSec"] == pytest.approx(5.0, abs=0.3)
