"""Admission for project mutations and the single-writer CAS fence."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import portalocker


class StorageConflict(RuntimeError):
    """An operation may be retried without changing its source."""


@contextmanager
def fence(state_dir: Path, name: str, *, shared: bool = False):
    locks = state_dir / "storage-locks"
    locks.mkdir(parents=True, exist_ok=True)
    with (locks / (sha256(name.encode()).hexdigest() + ".lock")).open("ab") as handle:
        flags = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
        try:
            portalocker.lock(handle, flags | portalocker.LOCK_NB)
        except portalocker.exceptions.LockException as exc:
            raise StorageConflict("Projeto ou operação de storage em uso. Tente novamente.") from exc
        try:
            yield
        finally:
            portalocker.unlock(handle)


@contextmanager
def mutation(settings, slug: str | None):
    if slug is None:
        yield
        return
    if settings.storage_backend.strip().lower() != "s3":
        with fence(settings.state_dir, "project:" + slug.casefold(), shared=True):
            yield
        return
    with fence(settings.state_dir, "dependencies", shared=True):
        with fence(settings.state_dir, "project:" + slug.casefold(), shared=True):
            from .storage_catalog import Catalog

            if not (settings.projects_dir / slug).is_dir() and Catalog(settings.state_dir).active(slug):
                raise StorageConflict("Restaure o projeto para HOT antes de editar")
            yield


def guarded_work(settings, slug, work):
    async def guarded():
        with mutation(settings, slug):
            return await work()
    return guarded
