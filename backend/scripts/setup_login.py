import argparse
from getpass import getpass
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy.exc import SQLAlchemyError

from app.core.auth import configure_login
from app.core.database import Base, SessionLocal, engine
from app.models.entities import AuthSession, AuthUser


def main() -> None:
    parser = argparse.ArgumentParser(description="在本机设置或重置股票账本的唯一管理员账号，同时撤销已有登录会话")
    parser.add_argument("--username", help="3 至 64 个字母、数字或 . _ @ -；首次默认 admin，重置时保留已有账号")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("请在本地交互终端运行此命令，密码不会显示或写入命令参数")
    try:
        password = getpass("新密码（至少 8 个字符）：")
        confirmation = getpass("再次输入密码：")
        if password != confirmation:
            parser.error("两次输入的密码不一致，未修改账号")
        Base.metadata.create_all(bind=engine, tables=[AuthUser.__table__, AuthSession.__table__])
        with SessionLocal() as db:
            existing = db.get(AuthUser, 1)
            username = args.username or (existing.username if existing else "admin")
            configure_login(db, username, password)
    except (KeyboardInterrupt, EOFError):
        parser.exit(1, "\n已取消，未修改账号。\n")
    except ValueError as exc:
        parser.error(str(exc))
    except SQLAlchemyError:
        parser.exit(1, "设置失败，请检查数据库连接及认证表的建表权限。\n")
    print(f"登录账号 {username} 已设置，旧会话已撤销。可直接在网页登录，无需重启后端。")


if __name__ == "__main__":
    main()
