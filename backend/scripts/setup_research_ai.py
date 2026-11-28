import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]


def write_configuration(path: Path, values: dict[str, str]) -> None:
    existing = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    pattern = re.compile(r"^\s*(?:export\s+)?(" + "|".join(values) + r")\s*=")
    lines = []
    written = set()
    for line in existing.splitlines():
        match = pattern.match(line)
        if not match:
            lines.append(line)
        elif match.group(1) not in written:
            key = match.group(1)
            lines.append(f"{key}={json.dumps(values[key], ensure_ascii=False)}")
            written.add(key)
    lines.extend(f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in values.items() if key not in written)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".research-ai-", delete=False) as output:
            temporary = Path(output.name)
            os.chmod(temporary, 0o600)
            output.write("\n".join(lines) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description="在本地设置资讯研究 AI，不验证密钥、不发起模型请求")
    parser.add_argument("--base-url", default="https://zorv.cc/v1")
    parser.add_argument("--model", default="gpt-6.1-sol")
    parser.add_argument("--api", choices=("responses", "chat_completions"), default="responses")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("请在本地交互终端运行，密钥不接受聊天内容或命令行参数。")
    try:
        address = urlsplit(args.base_url.strip())
        address.port
        local_http = address.scheme == "http" and address.hostname in {"localhost", "127.0.0.1", "::1"}
        if not address.hostname or (address.scheme != "https" and not local_http) or address.username or address.password or address.query or address.fragment:
            parser.error("接口地址必须是无凭据和查询参数的 HTTPS 地址；仅本机接口允许 HTTP。")
        if not args.model.strip() or len(args.model) > 128 or any(ord(character) < 32 for character in args.model):
            parser.error("模型名无效。")
        key = getpass("资讯研究模型 API Key（输入不显示）：").strip()
        if not key or any(character.isspace() or not 32 <= ord(character) < 127 for character in key):
            parser.error("密钥为空或包含无效字符，未修改配置。")
        write_configuration(ROOT / ".env", {
            "RESEARCH_AI_BASE_URL": args.base_url.strip().rstrip("/"),
            "RESEARCH_AI_MODEL": args.model.strip(), "RESEARCH_AI_API": args.api,
            "RESEARCH_AI_API_KEY": key,
        })
    except (KeyboardInterrupt, EOFError):
        parser.exit(1, "\n已取消，未修改配置。\n")
    except (ValueError, OSError):
        parser.exit(1, "设置失败，请检查接口地址或本地 .env 文件权限；密钥不会输出。\n")
    print("AI 配置已保存在本机 backend/.env，未调用模型。重启后端、刷新资讯研究后使用。")


if __name__ == "__main__":
    main()
