"""16 位单声道 PCM WAV 的解析、流式切片与写出（仅用标准库 wave）。

剪接只读取实际用到的采样区间，并按固定大小的块搬运 PCM：
用于读写音频的额外内存与上传总量、单句长度、成片长度无关。
"""
from __future__ import annotations

import wave
from typing import BinaryIO

BYTES_PER_SAMPLE = 2  # 16bit
# 每次从源读取 / 向成片写入的帧数。32768 帧 = 64 KiB（16 位单声道）。
# 这是剪接过程中唯一的 PCM 缓冲，大小恒定。
CHUNK_FRAMES = 32768


class WavFormatError(ValueError):
    """WAV 文件不符合要求（无法解析 / 非单声道 / 非 16 位 PCM）。"""


class ShortSourceReadError(ValueError):
    """选中的句段在源 WAV 中读不够采样点（文件被截断等）。"""

    def __init__(
        self,
        label: str,
        version: str,
        start: int,
        end: int,
        expected_frames: int,
        got_frames: int,
    ) -> None:
        self.label = label
        self.version = version
        self.start = start
        self.end = end
        self.expected_frames = expected_frames
        self.got_frames = got_frames
        super().__init__(
            f"{label}: 第 {start}..{end} 采样点区间需要 {expected_frames} 个采样点，"
            f"实际只读到 {got_frames} 个"
        )

    @property
    def details(self) -> dict:
        return {
            "version": self.version,
            "source_start_sample": self.start,
            "source_end_sample": self.end,
            "expected_frames": self.expected_frames,
            "read_frames": self.got_frames,
        }


class WavSource:
    """已打开并校验过的源 WAV；只解析文件头，不缓存 PCM。"""

    def __init__(self, reader: wave.Wave_read, label: str, version: str) -> None:
        self._reader = reader
        self.label = label
        self.version = version
        self.sample_rate = reader.getframerate()
        self.n_frames = reader.getnframes()

    @classmethod
    def open(cls, fileobj: BinaryIO, label: str, version: str) -> "WavSource":
        """打开文件对象并做与原实现相同的格式校验。"""
        reader: wave.Wave_read | None = None
        try:
            fileobj.seek(0)
            reader = wave.open(fileobj, "rb")
            channels = reader.getnchannels()
            width = reader.getsampwidth()
            comptype = reader.getcomptype()
        except (wave.Error, EOFError, OSError) as exc:
            raise WavFormatError(f"{label}: 无法解析为 WAV 文件（{exc}）") from exc
        try:
            if comptype != "NONE":
                raise WavFormatError(
                    f"{label}: 仅支持未压缩 PCM，实际压缩类型 {comptype!r}"
                )
            if channels != 1:
                raise WavFormatError(f"{label}: 仅支持单声道，实际 {channels} 声道")
            if width != BYTES_PER_SAMPLE:
                raise WavFormatError(
                    f"{label}: 仅支持 16 位 PCM，实际位深 {width * 8} 位"
                )
        except Exception:
            reader.close()
            raise
        return cls(reader, label, version)

    def close(self) -> None:
        # Wave_read.close() 只释放解析状态，不关闭调用方传入的文件对象。
        self._reader.close()

    def __enter__(self) -> "WavSource":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def copy_range(
        self,
        start: int,
        end: int,
        out: wave.Wave_write,
        *,
        chunk_frames: int | None = None,
    ) -> int:
        """把源区间 [start, end) 按块写入 out；返回写入帧数。

        读不够（文件短于文件头声明）时抛 ShortSourceReadError。
        chunk_frames 默认在调用时取模块常量 CHUNK_FRAMES。
        """
        if chunk_frames is None:
            chunk_frames = CHUNK_FRAMES
        if chunk_frames < 1:
            raise ValueError("chunk_frames 必须为正整数")
        total = end - start
        if total <= 0:
            return 0
        try:
            self._reader.setpos(start)
        except (wave.Error, OSError, EOFError) as exc:
            raise ShortSourceReadError(
                self.label, self.version, start, end, total, 0
            ) from exc

        copied = 0
        while copied < total:
            want = min(total - copied, chunk_frames)
            try:
                data = self._reader.readframes(want)
            except (wave.Error, OSError, EOFError) as exc:
                raise ShortSourceReadError(
                    self.label, self.version, start, end, total, copied
                ) from exc
            got = len(data) // BYTES_PER_SAMPLE
            if got != want:
                raise ShortSourceReadError(
                    self.label, self.version, start, end, total, copied + got
                )
            out.writeframesraw(data)
            copied += want
        return copied
