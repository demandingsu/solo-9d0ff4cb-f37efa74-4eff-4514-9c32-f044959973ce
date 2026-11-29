"""任务产物落盘存储：meta.json / manifest.json / output.wav。"""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path

_JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")


class JobStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def new_job_id() -> str:
        return uuid.uuid4().hex[:12]

    @staticmethod
    def valid_id(job_id: str) -> bool:
        return bool(_JOB_ID_RE.match(job_id))

    def _dir(self, job_id: str) -> Path:
        return self.root / job_id

    def write_json(self, job_id: str, name: str, payload: dict) -> None:
        d = self._dir(job_id)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f".{name}.tmp"
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, d / name)

    def read_json(self, job_id: str, name: str) -> dict | None:
        p = self._dir(job_id) / name
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    # -- 成片 WAV 先写临时文件，核对完整后才原子发布 ----------------------

    def audio_tmp_path(self, job_id: str) -> Path:
        d = self._dir(job_id)
        d.mkdir(parents=True, exist_ok=True)
        return d / ".output.wav.part"

    def publish_audio(self, job_id: str, tmp_path: Path) -> None:
        os.replace(tmp_path, self._dir(job_id) / "output.wav")

    def discard_audio(self, tmp_path: Path) -> None:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass

    def remove_job(self, job_id: str) -> None:
        # 任务目录只含本次提交的产物，退回时整个清掉，不留半成品。
        shutil.rmtree(self._dir(job_id), ignore_errors=True)

    def audio_path(self, job_id: str) -> Path | None:
        p = self._dir(job_id) / "output.wav"
        return p if p.is_file() else None

    def list_jobs(self) -> list[dict]:
        jobs = []
        for d in self.root.iterdir():
            if not d.is_dir() or not self.valid_id(d.name):
                continue
            meta = self.read_json(d.name, "meta.json")
            if meta:
                jobs.append({
                    "job_id": d.name,
                    "status": meta["status"],
                    "created_at": meta["created_at"],
                })
        jobs.sort(key=lambda j: j["created_at"], reverse=True)
        return jobs
