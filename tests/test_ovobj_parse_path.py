"""OVOBJ 解析：未压缩样本不该先走一遍注定失败的 pyovobj。

对应用户反馈：切到二维地图很慢。实测 50KB 的 ``.ovobj`` 解析要 7.5 秒，
其中 pyovobj（会先导入 geopandas/shapely）失败前就占掉 1.2 秒以上，
自研扫描只要 49 毫秒。
"""

from __future__ import annotations

import time

import pytest

from fx.features.map.infrastructure.ovital import ovobj as ovobj_mod
from fx.features.map.infrastructure.ovital.errors import OvitalDecodeError, OvitalFormatError


def _plain_ovobj() -> bytes:
    """构造一个未压缩的 OviO 头。真实样本也走这条路。"""
    return b"OviO" + b"\x00" * 64


def test_uncompressed_sample_skips_pyovobj(monkeypatch: pytest.MonkeyPatch) -> None:
    """解压不出载荷时，直接走自研扫描，不再尝试 pyovobj。"""
    called: list[int] = []

    def boom(*_args, **_kwargs):  # noqa: ANN002, ANN003
        called.append(1)
        raise AssertionError("未压缩样本不该调用 pyovobj")

    monkeypatch.setattr(ovobj_mod, "read_ovobj_via_pyovobj", boom)
    monkeypatch.setattr(ovobj_mod, "try_decompress_ovobj", lambda _data: None)

    with pytest.raises(OvitalDecodeError):
        ovobj_mod.read_ovobj_bytes(_plain_ovobj(), name="demo.ovobj")
    assert called == [], "pyovobj 被调用了"


def test_compressed_sample_still_tries_pyovobj(monkeypatch: pytest.MonkeyPatch) -> None:
    """能解压出载荷时，仍交给 pyovobj 解析，保持对压缩格式的支持。"""
    called: list[int] = []

    def fake_lib(_data, *, name: str = ""):  # noqa: ANN001, ARG001
        called.append(1)
        return None

    monkeypatch.setattr(ovobj_mod, "read_ovobj_via_pyovobj", fake_lib)
    monkeypatch.setattr(ovobj_mod, "try_decompress_ovobj", lambda _data: b"payload")

    with pytest.raises(OvitalDecodeError):
        ovobj_mod.read_ovobj_bytes(_plain_ovobj(), name="demo.ovobj")
    assert called == [1], "压缩样本仍应尝试 pyovobj"


def test_bad_magic_still_rejected_fast() -> None:
    """不是 OviO 的文件立刻报错，不做任何扫描。"""
    started = time.perf_counter()
    with pytest.raises(OvitalFormatError):
        ovobj_mod.read_ovobj_bytes(b"NOPE" + b"\x00" * 32)
    assert (time.perf_counter() - started) < 0.05


def test_decompress_probe_is_cheap() -> None:
    """解压探测本身要足够便宜，才能放在最前面当门禁。"""
    data = _plain_ovobj()
    started = time.perf_counter()
    for _ in range(20):
        ovobj_mod.try_decompress_ovobj(data)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert elapsed_ms < 200, f"20 次解压探测用了 {elapsed_ms:.0f}ms"


def test_late_zlib_stream_is_still_detected() -> None:
    """压缩流出现在文件靠后位置时也要认出来，不能只看开头几百字节。"""
    import zlib

    from fx.features.map.infrastructure.ovital.ovobj_pyovobj import _looks_compressed

    payload = zlib.compress(b"hello ovobj " * 200)
    # 前面垫 4KB 的头部字节，模拟载荷不在文件开头
    late = b"OviO" + b"\x00" * 4092 + payload
    assert _looks_compressed(late) is True
    assert _looks_compressed(b"OviO" + b"\x00" * 64) is False


def test_plain_sample_with_78_bytes_is_not_misjudged() -> None:
    """未压缩样本里碰巧出现 0x78 也不能直接当成压缩流，要有第二个字节配得上。"""
    from fx.features.map.infrastructure.ovital.ovobj_pyovobj import _looks_compressed

    # 0x78 后面跟 0x00，不构成 zlib 头
    tricky = b"OviO" + b"\x78\x00" * 32
    assert _looks_compressed(tricky) is False
