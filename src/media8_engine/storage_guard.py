"""Admission for project mutations and the single-writer CAS fence."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
import time

import portalocker


class StorageConflict(RuntimeError):
    """An operation may be retried without changing its source."""


class StorageUnavailable(RuntimeError):
    """Remote storage backend unavailable."""


@contextmanager
def fence(state_dir: Path, name: str, *, shared: bool = False, timeout: float = 0.0):
    locks = state_dir / "storage-locks"
    locks.mkdir(parents=True, exist_ok=True)
    with (locks / (sha256(name.encode()).hexdigest() + ".lock")).open("ab") as handle:
        flags = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
        deadline = time.monotonic() + timeout if timeout > 0 else None
        while True:
            try:
                portalocker.lock(handle, flags | portalocker.LOCK_NB)
                break
            except portalocker.exceptions.LockException as exc:
                if deadline is None or time.monotonic() >= deadline:
                    raise StorageConflict(f"Projeto ou operação de storage em uso ({name}). Tente novamente.") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            portalocker.unlock(handle)


@contextmanager
def mutation(settings, slug: str | None, *, hold_dependencies: bool = True):
    if slug is None:
        yield
        return
    is_s3 = settings.storage_backend.strip().lower() == "s3"
    with ExitStack() as stack:
        if is_s3 and hold_dependencies:
            stack.enter_context(fence(settings.state_dir, "dependencies", shared=True))
        stack.enter_context(fence(settings.state_dir, "project:" + slug.casefold(), shared=True))
        if is_s3:
            from .storage_catalog import Catalog

            if not (settings.projects_dir / slug).is_dir() and Catalog(settings.state_dir).active(slug):
                raise StorageConflict("Restaure o projeto para HOT antes de editar")
        yield


def guarded_work(settings, slug, work):
    async def guarded():
        with mutation(settings, slug, hold_dependencies=False):
            return await work()
    return guarded
