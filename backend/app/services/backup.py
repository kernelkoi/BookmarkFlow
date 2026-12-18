"""Database backups in ``data/backups``, taken with SQLite's online backup API."""

import errno
import logging
import os
import re
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp

NAME_TIME_FORMAT = "%Y%m%d-%H%M%S"
ISO_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_BACKUP_NAME_RE = re.compile(r"bookmarkflow-(\d{8}-\d{6})-([A-Za-z0-9_-]+)\.db\Z")
_FIXED_NAME_RE = re.compile(r"bookmarkflow-(\d{8}-\d{6})-v[23]\.db\Z")
_UNSAFE_TAG_RE = re.compile(r"[^A-Za-z0-9_-]+")


class DatabaseInUseError(RuntimeError):
    """Another process or connection is using this data directory."""


@contextmanager
def database_lock(db_path: Path) -> Iterator[None]:
    """Exclude other BookmarkFlow service instances and maintenance for this library."""
    db_path = db_path.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the lock file: unlinking it can let different processes lock different inodes.
    with db_path.with_name(db_path.name + ".lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise DatabaseInUseError(
                f"数据库正在使用：{db_path}。请先停止使用此数据目录的 BookmarkFlow。"
            ) from exc
        yield  # Closing the file also releases the OS lock, including on process exit.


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
    target = _reserve_rotating_target(backups_dir, safe_tag)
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


def create_fixed_backup(db_path: Path, fixed_dir: Path, *, tag: str = "v2") -> Path:
    """Copy the whole database, WAL included, into a pinned migration backup.

    The file is named ``bookmarkflow-YYYYmmdd-HHMMSS-<tag>.db`` (UTC) in ``fixed_dir``, which
    callers keep outside the rotating ``backups_dir``. The target is created with
    ``O_CREAT|O_EXCL``, so two callers can never share a name; a taken name moves on to the
    next second. The copy is integrity-checked, and a failed copy deletes only the file this
    call reserved, never another caller's backup.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{db_path}")
    fixed_dir.mkdir(parents=True, exist_ok=True)
    target = _reserve_fixed_target(fixed_dir, tag=tag)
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


def _reserve_fixed_target(fixed_dir: Path, *, tag: str = "v2") -> Path:
    """Start after the newest pinned backup, then let the filesystem arbitrate collisions."""
    start = _utcnow().replace(microsecond=0)
    latest = max((_fixed_stamp_of(name) for name in _names(fixed_dir)), default="")
    if latest:
        latest_time = datetime.strptime(latest, NAME_TIME_FORMAT).replace(tzinfo=UTC)
        if latest_time >= start:
            start = latest_time + timedelta(seconds=1)
    return _reserve_backup_path(fixed_dir, start, tag)


def _reserve_rotating_target(backups_dir: Path, tag: str) -> Path:
    start = datetime.strptime(_next_stamp(backups_dir), NAME_TIME_FORMAT)
    return _reserve_backup_path(backups_dir, start, tag)


def _reserve_backup_path(directory: Path, start: datetime, tag: str) -> Path:
    for offset in range(100_000):
        stamp = (start + timedelta(seconds=offset)).strftime(NAME_TIME_FORMAT)
        target = directory / f"bookmarkflow-{stamp}-{tag}.db"
        try:
            with target.open("xb"):
                pass
        except FileExistsError:
            continue
        return target
    raise RuntimeError("无法为备份取得唯一文件名")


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


def _check_integrity(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise sqlite3.DatabaseError("备份文件无法通过完整性校验")


def _stop_if_busy(status: int, _remaining: int = 0, _total: int = 0) -> None:
    # sqlite3.Connection.backup otherwise retries SQLITE_BUSY/SQLITE_LOCKED indefinitely.
    if (status & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise DatabaseInUseError("数据库正在使用，请关闭服务或 SQLite 工具后重试")


def _standalone_snapshot(source: sqlite3.Connection, path: Path) -> None:
    """Copy as a self-contained SQLite file with no dependency on sidecars."""
    with closing(sqlite3.connect(path, isolation_level=None)) as destination:
        source.backup(destination, progress=_stop_if_busy)
        _require_delete_journal(destination)
        destination.execute("PRAGMA trusted_schema = OFF")
        _check_integrity(destination)


def _require_delete_journal(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
        raise DatabaseInUseError("无法切换数据库的日志模式，请关闭服务或 SQLite 工具后重试")


def _restore_existing(db_path: Path, backups_dir: Path, staged: Path) -> Path:
    with closing(sqlite3.connect(
        f"{db_path.as_uri()}?mode=rw", uri=True, isolation_level=None, timeout=0.25
    )) as current:
        try:
            # EXCLUSIVE locking mode keeps the file lock after rollback. Unlike a WAL file
            # check, this excludes SQLite readers/writers through both copies below.
            current.execute("PRAGMA locking_mode = EXCLUSIVE")
            current.execute("BEGIN EXCLUSIVE")
            current.rollback()
            # SQLite cannot restore different page sizes into a WAL destination. Switching
            # mode here checkpoints through SQLite, without removing sidecars ourselves.
            _require_delete_journal(current)
        except sqlite3.OperationalError as exc:
            _stop_if_busy(getattr(exc, "sqlite_errorcode", 0))
            raise

        backups_dir.mkdir(parents=True, exist_ok=True)
        safety = _reserve_rotating_target(backups_dir, "before-restore")
        try:
            _standalone_snapshot(current, safety)
        except BaseException:
            safety.unlink(missing_ok=True)
            raise

        try:
            # Backup commits as one SQLite transaction on the already locked connection.
            # Closing that connection before replacing its file would create a write gap.
            with closing(sqlite3.connect(f"{staged.as_uri()}?mode=ro", uri=True)) as prepared:
                prepared.backup(current, progress=_stop_if_busy)
        except (OSError, RuntimeError, sqlite3.DatabaseError) as exc:
            raise RuntimeError(f"{exc}；恢复前的数据库副本：{safety}") from exc
        return safety


def _refuse_sidecars(path: Path, description: str) -> None:
    for suffix in ("-journal", "-wal", "-shm"):
        if os.path.lexists(path.with_name(path.name + suffix)):
            raise RuntimeError(f"{description}存在 SQLite 日志文件（{suffix}）：{path}，已停止恢复")


def _file_identity(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _stage_archive(source: Path, staged: Path, *, expected_version: int = 3) -> None:
    from app.db import INSIGHTS_SCHEMA_VERSION, validate_restore_snapshot
    from app.services.insights_schema import reset_permissions

    # Our backup API copies committed WAL pages into one standalone file. Do not open
    # an archive through SQLite here: even mode=ro may add -wal/-shm beside the source.
    _refuse_sidecars(source, "备份源不是独立快照，")
    identity = _file_identity(source)
    shutil.copyfile(source, staged)
    if _file_identity(source) != identity:
        raise RuntimeError(f"复制期间备份源发生变化：{source}，已停止恢复")
    _refuse_sidecars(source, "备份源不是独立快照，")
    with closing(sqlite3.connect(staged, isolation_level=None)) as prepared:
        prepared.execute("PRAGMA trusted_schema = OFF")
        _require_delete_journal(prepared)
        _check_integrity(prepared)
        validate_restore_snapshot(prepared, expected_version=expected_version)
        if expected_version == INSIGHTS_SCHEMA_VERSION:
            prepared.execute("BEGIN IMMEDIATE")
            try:
                reset_permissions(prepared)
                prepared.commit()
            except BaseException:
                prepared.rollback()
                raise
            _check_integrity(prepared)


def restore_backup(
    db_path: Path, backups_dir: Path, source: Path, *, expected_version: int = 3
) -> Path | None:
    """Restore a verified standalone archive, preserving it and making a pre-restore copy."""
    source = source.resolve()
    db_path = db_path.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"备份文件不存在：{source}")
    with database_lock(db_path):
        existed = db_path.exists()
        if existed and source.samefile(db_path):
            raise ValueError("不能把数据库恢复到它自己")
        directory = Path(mkdtemp(prefix=".restoring-", dir=db_path.parent))
        try:
            staged = directory / "snapshot.db"
            _stage_archive(source, staged, expected_version=expected_version)
            if existed:
                return _restore_existing(db_path, backups_dir, staged)
            # A prior database's hot journal may otherwise roll back pages in our new file.
            _refuse_sidecars(db_path, "目标主库缺失，但")
            # Atomically publish without overwriting a file that appeared during validation.
            if os.name == "nt":
                staged.rename(db_path)
            else:
                os.link(staged, db_path)
            return None
        finally:
            # Once SQLite has committed or the new file has been published, failing to clean
            # up the staged copy must not turn the restore into a reported failure.
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                logging.getLogger(__name__).warning("未能清理恢复暂存目录 %s：%s", directory, exc)
