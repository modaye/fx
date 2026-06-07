"""
HMAC 密钥（签发端与 FX 客户端须一致）。

生产分发前请替换为随机长密钥，并仅将编译后的 FX 交给用户；
签发工具在受控环境使用同一密钥或 ``FX_LICENSE_SECRET`` 环境变量。
"""

from __future__ import annotations

import os

# 生产默认密钥（与签发端 ``FX_LICENSE_SECRET`` 须一致；勿提交到公开仓库）
_DEFAULT_SECRET = b"PHjf7o8PM_BSxlyL5dyOUPSjfDg7o-Wspw6kbJaOz-IIPCO3ZiUanijDFLXZ4hiO"


def license_hmac_secret() -> bytes:
    """返回用于注册码签名/校验的密钥字节。"""
    raw = os.environ.get("FX_LICENSE_SECRET", "").strip()
    if raw:
        return raw.encode("utf-8")
    return _DEFAULT_SECRET
