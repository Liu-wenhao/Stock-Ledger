from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


REPOSITORIES = {
    "last30days": ("https://github.com/mvanhorn/last30days-skill.git", "64b1f006f800640022ce07f51de5ce56aad34b76"),
    "agent-reach": ("https://github.com/Panniantong/Agent-Reach.git", "a8ab1e9a2475957d759eac2dbedfe91b0a1e1021"),
}


def run(argv: list[str], *, cwd: Path | None = None) -> None:
    subprocess.run(argv, cwd=cwd, check=True, shell=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="隔离安装资讯研究的免密钥采集组件，不安装浏览器、系统组件或登录渠道")
    parser.add_argument("--dir", type=Path, default=Path(__file__).resolve().parents[2] / ".tools" / "research")
    directory = parser.parse_args().dir.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "home").mkdir(exist_ok=True)
    for name, (repository, commit) in REPOSITORIES.items():
        checkout = directory / name
        if (checkout / ".git").exists():
            installed = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
            if installed != commit:
                raise RuntimeError(f"{checkout} 已有其他版本；未重置，请使用新的 --dir")
            continue
        if checkout.exists():
            raise RuntimeError(f"{checkout} 已存在，未覆盖；请使用新的 --dir")
        run(["git", "init", "-q", str(checkout)])
        run(["git", "remote", "add", "origin", repository], cwd=checkout)
        if name == "last30days":
            run(["git", "sparse-checkout", "set", "skills/last30days"], cwd=checkout)
        run(["git", "fetch", "--depth", "1", "origin", commit], cwd=checkout)
        run(["git", "checkout", "--detach", "FETCH_HEAD"], cwd=checkout)
    python = directory / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        run([sys.executable, "-m", "venv", str(directory / ".venv")])
    run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "scrapling==0.5.1", str(directory / "agent-reach")])
    run([str(python), "-I", "-c", "from scrapling import Selector; from agent_reach.channels.web import WebChannel; print('Research dependencies ready')"])
    print(f"安装完成：{directory}。网页进入菜单不会采集，只在手动点击开始后调用公开来源。")


if __name__ == "__main__":
    main()
