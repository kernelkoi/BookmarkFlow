"""Database backups in ``data/backups``, taken with SQLite's online backup API."""

import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

NAME_TIME_FORMAT = "%Y%m%d-%H%M%S"
ISO_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_BACKUP_NAME_RE = re.compile(r"bookmarkflow-(\d{8}-\d{6})-([A-Za-z0-9_-]+)\.db\Z")
_FIXED_NAME_RE = re.compile(r"bookmarkflow-(\d{8}-\d{6})-v2\.db\Z")
_UNSAFE_TAG_RE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass
class BackupInfo:
    filename: str
    size_bytes: int
    created_at: str


def create_backup(db_path: Path, backups_dir: Path, tag: str, keep: int = 20) -> Path:
    """Copy the whole database, WAL content included, into a new file in ``backups_dir``.

    The file is named ``bookmarkflow-YYYYmmdd-HHMMSS-tag.db`` (UTC). Two backups
    within one second never share a name, so nothing is overwritten. When more
    than ``keep`` backups exist, the oldest ones are deleted.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{db_path}")
    backups_dir.mkdir(parents=True, exist_ok=True)
    safe_tag = _UNSAFE_TAG_RE.sub("-", tag).strip("-") or "backup"
    target = backups_dir / f"bookmarkflow-{_next_stamp(backups_dir)}-{safe_tag}.db"
    try:
        with (
            closing(sqlite3.connect(db_path)) as source,
            closing(sqlite3.connect(target)) as destination,
        ):
            source.backup(destination)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    _prune(backups_dir, keep)
    return target


def create_fixed_backup(db_path: Path, fixed_dir: Path) -> Path:
    """Copy the whole database, WAL included, into a pinned migration backup.

    The file is named ``bookmarkflow-YYYYmmdd-HHMMSS-v2.db`` (UTC) in ``fixed_dir``, which
    callers keep outside the rotating ``backups_dir``. The target is created with
    ``O_CREAT|O_EXCL``, so two callers can never share a name; a taken name moves on to the
    next second. The copy is integrity-checked, and a failed copy deletes only the file this
    call reserved, never another caller's backup.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{db_path}")
    fixed_dir.mkdir(parents=True, exist_ok=True)
    target, descriptor = _reserve_fixed_target(fixed_dir)
    os.close(descriptor)
    try:
        with (
            closing(sqlite3.connect(db_path)) as source,
            closing(sqlite3.connect(target)) as destination,
        ):
            source.backup(destination)
        check = sqlite3.connect(target)
        try:
            result = check.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            check.close()
        if result != "ok":
            raise sqlite3.DatabaseError(f"固定备份完整性校验失败：{result}")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


def _reserve_fixed_target(fixed_dir: Path) -> tuple[Path, int]:
    """Exclusively create and return the next free pinned-backup path and its descriptor."""
    start = _utcnow().replace(microsecond=0)
    latest = max((_fixed_stamp_of(name) for name in _names(fixed_dir)), default="")
    if latest:
        latest_time = datetime.strptime(latest, NAME_TIME_FORMAT).replace(tzinfo=UTC)
        if latest_time >= start:
            start = latest_time + timedelta(seconds=1)
    for offset in range(0, 100_000):
        stamp = (start + timedelta(seconds=offset)).strftime(NAME_TIME_FORMAT)
        target = fixed_dir / f"bookmarkflow-{stamp}-v2.db"
        try:
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        return target, descriptor
    raise RuntimeError("无法为固定备份取得唯一文件名")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _fixed_stamp_of(filename: str) -> str:
    match = _FIXED_NAME_RE.match(filename)
    return match.group(1) if match else ""


def list_backups(backups_dir: Path) -> list[BackupInfo]:
    """Backups in the directory, newest first; files with other names are ignored."""
    if not backups_dir.is_dir():
        return []
    backups: list[BackupInfo] = []
    with os.scandir(backups_dir) as entries:
        for entry in entries:
            match = _BACKUP_NAME_RE.match(entry.name)
            if match is None or not entry.is_file():
                continue
            created = datetime.strptime(match.group(1), NAME_TIME_FORMAT).replace(tzinfo=UTC)
            backups.append(
                BackupInfo(
                    filename=entry.name,
                    size_bytes=entry.stat().st_size,
                    created_at=created.strftime(ISO_TIME_FORMAT),
                )
            )
    backups.sort(key=lambda info: (info.created_at, info.filename), reverse=True)
    return backups


def _next_stamp(backups_dir: Path) -> str:
    """UTC stamp for the next file name, pushed past existing stamps so names stay unique."""
    stamp = datetime.now(UTC).replace(microsecond=0)
    latest = max((_stamp_of(name) for name in _names(backups_dir)), default="")
    if latest and stamp.strftime(NAME_TIME_FORMAT) <= latest:
        stamp = datetime.strptime(latest, NAME_TIME_FORMAT).replace(tzinfo=UTC)
        stamp += timedelta(seconds=1)
    return stamp.strftime(NAME_TIME_FORMAT)


def _names(backups_dir: Path) -> list[str]:
    try:
        return os.listdir(backups_dir)
    except OSError:
        return []


def _stamp_of(filename: str) -> str:
    match = _BACKUP_NAME_RE.match(filename)
    return match.group(1) if match else ""


def _prune(backups_dir: Path, keep: int) -> None:
    """Delete everything past the newest ``keep`` backups; ``keep`` of 0 or less keeps all."""
    if keep <= 0:
        return
    for info in list_backups(backups_dir)[keep:]:
        for suffix in ("", "-wal", "-shm"):
            (backups_dir / (info.filename + suffix)).unlink(missing_ok=True)


def _integrity_ok(path: Path) -> bool:
    """Whether ``path`` is a readable SQLite database whose ``integrity_check`` is ``ok``."""
    if not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        return False


def _looks_like_library(path: Path) -> bool:
    """Whether ``path`` has the tables a BookmarkFlow database must have."""
    required = {"sources", "folders", "resources", "items", "ws_folders", "ws_items"}
    try:
        with closing(sqlite3.connect(path)) as conn:
            names = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
    except sqlite3.DatabaseError:
        return False
    return required <= names


def restore_backup(db_path: Path, backups_dir: Path, source: Path) -> Path | None:
    """Replace ``db_path`` with ``source``, after a verified copy of the current database.

    Refuses a source that is not a readable BookmarkFlow database, and refuses to run while the
    database looks live (a non-empty ``-wal`` sidecar means a writer is still attached), so stop
    the service first. The current database is first copied into ``backups_dir`` as
    ``before-restore``; the old ``-wal``/``-shm`` sidecars are removed so the restored file is
    authoritative. Returns the safety copy (or ``None`` when there was no current database).
    """
    source = Path(source)
    if not source.is_file():
        raise FileNotFoundError(f"备份文件不存在：{source}")
    if db_path.exists() and source.resolve() == db_path.resolve():
        raise ValueError("不能把数据库恢复到它自己")
    if not _integrity_ok(source):
        raise sqlite3.DatabaseError(f"备份文件无法通过完整性校验，或不是 SQLite 数据库：{source}")
    if not _looks_like_library(source):
        raise sqlite3.DatabaseError(f"备份文件不是 BookmarkFlow 数据库（缺少必要的表）：{source}")
    wal = db_path.with_name(db_path.name + "-wal")
    if wal.exists() and wal.stat().st_size > 0:
        raise RuntimeError("数据库看起来正在运行（存在未合并的 -wal 文件），请先停止服务再恢复")
    safety = None
    if db_path.is_file():
        safety = create_backup(db_path, backups_dir, "before-restore")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    staged = db_path.with_name(db_path.name + ".restoring")
    staged.unlink(missing_ok=True)
    try:
        with (
            closing(sqlite3.connect(source)) as src,
            closing(sqlite3.connect(staged)) as dst,
        ):
            src.backup(dst)
        for suffix in ("-wal", "-shm"):
            (db_path.parent / (db_path.name + suffix)).unlink(missing_ok=True)
        os.replace(staged, db_path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return safety
