import os
import json
import base64
import hashlib
from pathlib import Path

MAX_USES = 10  # 允许的最大使用次数
DATA_FILE = Path.home() / ".app_usage_data-v2"  # 隐藏的配置文件


def simple_encrypt(data: str, key: str) -> str:
    """简单的加密函数"""
    encoded = []
    for i, c in enumerate(data):
        key_c = key[i % len(key)]
        encoded_c = chr(ord(c) + ord(key_c) % 256)
        encoded.append(encoded_c)
    return base64.urlsafe_b64encode("".join(encoded).encode()).decode()


def simple_decrypt(encrypted_data: str, key: str) -> str:
    """简单的解密函数"""
    try:
        decoded = base64.urlsafe_b64decode(encrypted_data.encode()).decode()
        data = []
        for i, c in enumerate(decoded):
            key_c = key[i % len(key)]
            data_c = chr(ord(c) - ord(key_c) % 256)
            data.append(data_c)
        return "".join(data)
    except:
        return ""  # 解密失败返回空字符串


def get_machine_id() -> str:
    """获取简易机器标识"""
    try:
        # 使用用户名+主机名作为机器标识
        return os.getlogin() + "@" + os.uname().nodename
    except:
        return "default_machine"


def check_usage():
    # 使用机器ID作为加密密钥的一部分
    key = hashlib.sha256(get_machine_id().encode()).hexdigest()[:16]

    if not DATA_FILE.exists():
        # 首次使用，初始化数据
        data = {"uses": 1, "machine": get_machine_id()}
        encrypted = simple_encrypt(json.dumps(data), key)
        DATA_FILE.write_text(encrypted)
        return True

    # 读取并验证数据
    encrypted = DATA_FILE.read_text()
    decrypted = simple_decrypt(encrypted, key)

    if not decrypted:
        # 解密失败（可能被篡改）
        return False

    try:
        data = json.loads(decrypted)
        if data.get("machine") != get_machine_id():
            # 检测到不同机器（或篡改）
            return False

        if data["uses"] >= MAX_USES:
            return False

        # 更新使用计数
        data["uses"] += 1
        encrypted = simple_encrypt(json.dumps(data), key)
        DATA_FILE.write_text(encrypted)
        return True
    except:
        return False


def has_count():
    if not DATA_FILE.exists():
        return False
    return MAX_USES - json.loads(simple_decrypt(DATA_FILE.read_text(),
                                                hashlib.sha256(
                                                    get_machine_id().encode()).hexdigest()[
                                                :16]))["uses"]


# 使用示例


