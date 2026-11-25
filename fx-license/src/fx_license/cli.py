"""开发者 CLI：查看设备码、签发与验证注册码。"""

from __future__ import annotations

import argparse
import sys
from datetime import date

from fx_license.codec import issue_license_code, validate_license_code
from fx_license.device import device_fingerprint


def _parse_expires(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        msg = f"无效日期（须 YYYY-MM-DD）: {text}"
        raise argparse.ArgumentTypeError(msg) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FX 离线注册码工具")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("device", help="输出本机设备码")

    p_issue = sub.add_parser("issue", help="为设备码签发注册码")
    p_issue.add_argument("--device", "-d", required=True, help="32 位设备码")
    p_issue.add_argument(
        "--expires",
        "-e",
        required=True,
        type=_parse_expires,
        help="到期日 YYYY-MM-DD（含当天有效）",
    )

    p_verify = sub.add_parser("verify", help="校验注册码")
    p_verify.add_argument("--code", "-c", required=True, help="FX1-... 注册码")
    p_verify.add_argument(
        "--device",
        "-d",
        default=None,
        help="指定设备码（默认本机）",
    )

    args = parser.parse_args(argv)

    if args.command == "device":
        print(device_fingerprint())
        return 0

    if args.command == "issue":
        code = issue_license_code(args.device, args.expires)
        print(code)
        return 0

    if args.command == "verify":
        result = validate_license_code(args.code, device_id=args.device)
        print(result.message)
        return 0 if result.ok else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
