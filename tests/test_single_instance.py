"""单实例守卫：环境变量旁路与主/次实例判定。"""

from __future__ import annotations

import uuid

from fx.ui.single_instance import SingleInstanceGuard, multi_instance_allowed


def test_multi_instance_allowed_env(monkeypatch) -> None:
    monkeypatch.delenv("FX_ALLOW_MULTI", raising=False)
    assert multi_instance_allowed() is False
    monkeypatch.setenv("FX_ALLOW_MULTI", "1")
    assert multi_instance_allowed() is True
    monkeypatch.setenv("FX_ALLOW_MULTI", "yes")
    assert multi_instance_allowed() is True
    monkeypatch.setenv("FX_ALLOW_MULTI", "0")
    assert multi_instance_allowed() is False


def test_single_instance_second_guard_yields(qapp, monkeypatch) -> None:
    """同一进程内第二次 ensure_primary 应失败（共享内存已被首实例占用）。"""
    monkeypatch.delenv("FX_ALLOW_MULTI", raising=False)
    key = f"FX.Test.SingleInstance.{uuid.uuid4().hex}"

    primary = SingleInstanceGuard(qapp, key=key)
    assert primary.ensure_primary() is True

    secondary = SingleInstanceGuard(qapp, key=key)
    assert secondary.ensure_primary() is False

    primary.deleteLater()
    qapp.processEvents()


def test_allow_multi_skips_guard(qapp, monkeypatch) -> None:
    monkeypatch.setenv("FX_ALLOW_MULTI", "1")
    key = f"FX.Test.SingleInstance.{uuid.uuid4().hex}"
    first = SingleInstanceGuard(qapp, key=key)
    second = SingleInstanceGuard(qapp, key=key)
    assert first.ensure_primary() is True
    assert second.ensure_primary() is True
    first.deleteLater()
    second.deleteLater()
    qapp.processEvents()
