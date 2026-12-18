"""``python -m app``: check that the database can be opened, then serve the application."""

import argparse
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from app.db import Database
from app.errors import ApiError
from app.main import app
from app.services.backup import DatabaseInUseError, database_lock, restore_backup

APP_DIR = Path(__file__).resolve().parent


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Command line of ``python -m app``; ``--host`` and ``--port`` override the environment."""
    settings = app.state.settings
    parser = argparse.ArgumentParser(
        prog="python -m app", description="启动 BookmarkFlow 后端：REST 接口、MCP 接口和前端页面。"
    )
    parser.add_argument("--host", default=settings.host, help="监听地址，默认 %(default)s")
    parser.add_argument(
        "--port", type=int, default=settings.port, help="监听端口，默认 %(default)s"
    )
    parser.add_argument("--reload", action="store_true", help="代码改动后自动重启（开发时使用）")
    parser.add_argument(
        "--migrate-v2",
        action="store_true",
        help="只把第 2 版数据库升级到第 3 版（先制作固定备份），完成后退出、不启动服务",
    )
    parser.add_argument(
        "--migrate-v3-to-v4",
        action="store_true",
        help="显式把第 3 版数据库升级到第 4 版（先制作固定备份），完成后退出、不启动服务",
    )
    parser.add_argument(
        "--restore",
        metavar="备份文件",
        help="从备份恢复数据库：先为当前库留一份副本，校验备份完整性，再替换。请先停止服务。",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    db: Database = app.state.db
    if args.migrate_v2:
        try:
            with database_lock(db.path):
                backup = db.migrate_v2()
        except (ApiError, DatabaseInUseError, OSError, sqlite3.DatabaseError) as exc:
            print(startup_failure(db, exc), file=sys.stderr)
            return 1
        print(f"数据库已升级到第 3 版。升级前备份：{backup}")
        return 0
    if args.migrate_v3_to_v4:
        try:
            with database_lock(db.path):
                backup = db.migrate_v3_to_v4()
        except (ApiError, DatabaseInUseError, OSError, sqlite3.DatabaseError) as exc:
            print(startup_failure(db, exc), file=sys.stderr)
            return 1
        print(f"数据库已升级到第 4 版。升级前固定备份：{backup}")
        return 0
    if args.restore:
        try:
            safety = restore_backup(
                db.path, db.backups_dir, Path(args.restore), expected_version=db.schema_version
            )
        except (OSError, sqlite3.DatabaseError, RuntimeError, ValueError) as exc:
            print(f"恢复失败：{exc}", file=sys.stderr)
            return 1
        print(f"已从备份恢复数据库：{args.restore}")
        if safety is not None:
            print(f"恢复前的数据库副本：{safety}")
        return 0
    try:
        # The Uvicorn worker takes its own lock in lifespan, also after a reload.
        with database_lock(db.path):
            db.init_schema()
    except (ApiError, DatabaseInUseError, OSError, sqlite3.DatabaseError) as exc:
        print(startup_failure(db, exc), file=sys.stderr)
        return 1
    if args.reload:
        uvicorn.run(
            "app.main:app",
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=[str(APP_DIR)],
        )
    else:
        log_cfg = (
            None if (sys.stdout is None or sys.stderr is None) else uvicorn.config.LOGGING_CONFIG
        )
        uvicorn.run(app, host=args.host, port=args.port, log_config=log_cfg)
    return 0


def startup_failure(db: Database, exc: Exception) -> str:
    """What to print when the database cannot be opened: the cause, the file and a way out."""
    reason = exc.message if isinstance(exc, ApiError) else str(exc)
    if isinstance(exc, DatabaseInUseError):
        hint = "处理办法：确认其他服务或维护命令已退出后再重试；不要移动数据库或删除锁文件。"
    elif isinstance(exc, ApiError) and exc.code == "migration_required":
        hint = (
            "处理办法：先运行 python -m app --migrate-v2 完成数据库升级"
            "（会先制作固定备份），然后再正常启动。"
        )
    elif isinstance(exc, ApiError) and exc.code == "already_migrated":
        hint = (
            "处理办法：数据库已经是第 3 版，直接正常启动即可，无需再迁移；"
            f"要回到升级前的库，先停写，再用 {db.fixed_backups_dir} 里的固定备份替换。"
        )
    else:
        hint = (
            "处理办法：把它移到别处后重新启动（会新建一个空库）；"
            f"要找回数据，用 {db.backups_dir} 目录里的备份文件替换它。"
        )
    return (
        "BookmarkFlow 启动失败：数据库无法打开。\n"
        f"原因：{reason}\n"
        f"数据库文件：{db.path}\n"
        f"{hint}"
    )


if __name__ == "__main__":
    sys.exit(main())
