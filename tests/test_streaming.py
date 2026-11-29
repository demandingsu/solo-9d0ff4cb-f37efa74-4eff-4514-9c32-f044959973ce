"""流式剪接回归：长录音、分块一致性、短读。

- 长录音：4 句、共 1.2M 帧（远超 64 KiB 块），逐采样点核对成片；
- 分块一致性：把 CHUNK_FRAMES 调成与句界都不对齐的质数，成片仍逐字节等于
  用默认块大小得到的结果；
- 短读：WAV 头声明 460 帧、文件只剩 440 帧，选中的末句读不够时整单 422，
  目录里不留 meta / manifest / 成片。
"""
import io
import json
import os
import struct
import wave

from conftest import RATE, make_wav_bytes, post_job
from app import audio as audio_mod
from app.main import store


def _ramp_wav(lens: list[int], values: list[int]):
    """每句恒定值 + 递增句界；返回 (wav 字节, 句界, 逐帧期望值)。"""
    samples: list[int] = []
    bounds = [0]
    for v, n in zip(values, lens):
        samples.extend([v] * n)
        bounds.append(bounds[-1] + n)
    return make_wav_bytes(samples), bounds, samples


def _original_spec(bounds: list[int]) -> dict:
    return {
        "max_output_samples": bounds[-1],
        "versions": {"original": {"first_sentence": 0, "boundaries": bounds}},
    }


def test_long_recording_exact(client):
    lens = [437_001, 330_777, 262_123, 200_011]
    values = [1000, 1001, 1002, 1003]
    original, bounds, expected = _ramp_wav(lens, values)
    total = bounds[-1]

    r = post_job(client, _original_spec(bounds), {"original": original})
    assert r.status_code == 201, r.text
    body = r.json()
    m = body["manifest"]
    assert m["total_output_samples"] == total
    assert m["segments"][-1]["output_end_sample"] == total

    out = client.get(f"/jobs/{body['job_id']}/audio")
    assert out.status_code == 200
    with wave.open(io.BytesIO(out.content), "rb") as w:
        assert w.getframerate() == RATE
        assert w.getnframes() == total
        raw = w.readframes(total)
    assert list(struct.unpack(f"<{total}h", raw)) == expected
    # 文件大小 = 标准 44 字节头 + 全部 PCM，说明每一帧都被写成
    assert os.path.getsize(store.audio_path(body["job_id"])) == 44 + total * 2


def test_chunking_does_not_change_bytes(client, monkeypatch):
    lens = [50_001, 40_003, 30_007, 20_011]
    original, bounds, _ = _ramp_wav(lens, [1000, 2001, 2002, 3003])

    first = post_job(client, _original_spec(bounds), {"original": original})
    assert first.status_code == 201, first.text

    monkeypatch.setattr(audio_mod, "CHUNK_FRAMES", 4093)  # 质数，与句界错开
    second = post_job(client, _original_spec(bounds), {"original": original})
    assert second.status_code == 201, second.text

    a = client.get(f"/jobs/{first.json()['job_id']}/audio").content
    b = client.get(f"/jobs/{second.json()['job_id']}/audio").content
    # 只有文件头之外的内容必须一致；WAV 头不带 job id，整份也应逐字节相同
    assert a == b


def test_short_source_read_rejected_and_nothing_published(client):
    lens = [100, 120, 110, 130]
    original, bounds, _ = _ramp_wav(lens, [1000, 1001, 1002, 1003])
    truncated = original[:-40]  # 截掉末 20 帧；RIFF/data 头仍声明 460 帧

    before = set(os.listdir(store.root))
    r = post_job(client, _original_spec(bounds), {"original": truncated})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "short_source_read"
    d = detail["details"]
    assert d["source_start_sample"] == 330
    assert d["source_end_sample"] == 460
    assert d["expected_frames"] == 130
    assert d["read_frames"] == 110

    # 没有新建任务目录，也没有半成品文件
    assert set(os.listdir(store.root)) == before
