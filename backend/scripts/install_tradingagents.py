from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys


VERSION = "0.7.1"
COMMIT = "c4544913a14ed3df5f1ed7b9e8483270ce20682a"
ROOT = Path(__file__).resolve().parents[2]


def install(directory: Path) -> Path:
    directory = directory.expanduser().resolve()
    if directory == ROOT or ROOT in directory.parents:
        raise ValueError("TradingAgents 必须隔离安装在股票账本目录以外。")
    source = directory / "source"
    if not source.exists():
        directory.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "git", "clone", "--depth", "1", "--branch", f"v{VERSION}", "--single-branch",
            "https://github.com/TauricResearch/TradingAgents.git", str(source),
        ], check=True)
    revision = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    if revision != COMMIT:
        raise ValueError("已有 TradingAgents 源码版本与接入版本不一致；请使用新的隔离目录，不会覆盖已有源码。")
    python = directory / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(directory / ".venv")], check=True)
    subprocess.run([str(python), "-m", "pip", "install", str(source)], check=True)
    subprocess.run([str(python), "-m", "pip", "check"], check=True)
    subprocess.run([str(python), "-c", "import tradingagents; print('TradingAgents', tradingagents.__version__)"], check=True)
    print(f"隔离安装完成：{directory}")
    print("重启股票账本后端后，在资讯研究页手动运行；安装不会调用模型或交易。")
    return python


def main() -> None:
    parser = argparse.ArgumentParser(description="隔离安装官方 TradingAgents，不修改股票账本的 Python 依赖。")
    parser.add_argument("--directory", type=Path, default=ROOT.parent / "trading-agents")
    args = parser.parse_args()
    install(args.directory)


if __name__ == "__main__":
    main()
