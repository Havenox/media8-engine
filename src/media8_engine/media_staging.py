"""Same-volume media staging with live reservations and orphan recovery."""

import errno
import shutil
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import portalocker
from fastapi import HTTPException


def check_space(directory: Path, required: int) -> None:
    if shutil.disk_usage(directory).free < required:
        raise HTTPException(507, detail="Espaço insuficiente no volume do projeto.")


@contextmanager
def handle_disk_full():
    try:
        yield
    except OSError as exc:
        if exc.errno not in {errno.ENOSPC, errno.EDQUOT}:
            raise
        raise HTTPException(507, detail="Espaço insuficiente no volume de staging.") from exc


@contextmanager
def stage_upload(settings, expected_size: int | None):
    root = settings.m8_studio_data.resolve() / ".media-portaria"
    root.mkdir(parents=True, exist_ok=True)
    floor = settings.media_portaria_min_free_mb * 1024 * 1024
    coordination = root / ".lock"
    directory = root / uuid4().hex
    with portalocker.Lock(coordination, mode="ab", timeout=30):
        for candidate in root.iterdir():
            if candidate.is_symlink() or not candidate.is_dir() or len(candidate.name) != 32:
                continue
            if not (candidate / ".active").exists():
                shutil.rmtree(candidate)
                continue
            with (candidate / ".active").open("r+b") as marker:
                try:
                    portalocker.lock(marker, portalocker.LOCK_EX | portalocker.LOCK_NB)
                except portalocker.exceptions.LockException:
                    continue
            shutil.rmtree(candidate)
        directory.mkdir()
        marker = (directory / ".active").open("x+b")
        portalocker.lock(marker, portalocker.LOCK_EX)
    reservation = directory / ".reserved"

    def reserve(amount: int) -> None:
        with portalocker.Lock(coordination, mode="ab", timeout=30):
            reserved_elsewhere = sum(
                int(entry.read_text()) for entry in root.glob("*/.reserved") if entry != reservation
            )
            check_space(root, floor + reserved_elsewhere + amount)
            reservation.write_text(str(amount))

    try:
        with handle_disk_full():
            reserve(expected_size or 0)
            yield directory, reserve
    finally:
        with portalocker.Lock(coordination, mode="ab", timeout=30):
            marker.close()
            shutil.rmtree(directory)
