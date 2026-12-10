"""Distribuição local e verificada do GSAP usado nas composições."""

import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

from .editorial_schema import asset

SOURCE = Path(__file__).resolve().parent / "seed/vendor/gsap.min.js"
SHA256 = "c174bfce53a729418d57a8ad8625e7247c793a22fef8e2851e3cfa3de9cd8280"
RELATIVE_URL = "assets/gsap.min.js"
SCRIPT_SRC = re.compile(rb"""(<script\b[^>]*?\bsrc\s*=\s*)(["'])([^"']+)\2""", re.I)


def bundled_bytes() -> bytes:
    try:
        data = SOURCE.read_bytes()
    except OSError as exc:
        raise ValueError("GSAP 3.14.2 local ausente no pacote da engine") from exc
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("GSAP 3.14.2 local com SHA-256 inválido")
    return data


def install(hf: Path, data: bytes) -> None:
    target = asset(hf, RELATIVE_URL)
    if target.is_symlink():
        raise ValueError("O GSAP do projeto deve ser um arquivo físico")
    target.parent.mkdir(parents=True, exist_ok=True)
    if (
        not target.is_file()
        or target.stat().st_nlink != 1
        or target.read_bytes() != data
    ):
        # Troca atômica sem modificar o inode de uma cópia anterior.
        from tempfile import NamedTemporaryFile

        with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            pending = Path(temp.name)
            temp.write(data)
        try:
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)


def remote_gsap(src: bytes) -> bool:
    parts = urlsplit(src.decode("utf-8", errors="replace"))
    return bool(parts.netloc and "gsap" in parts.path.lower())


def localize_legacy(data: bytes) -> bytes:
    def replace(match):
        if remote_gsap(match[3]):
            return match[1] + match[2] + RELATIVE_URL.encode() + match[2]
        return match[0]

    return SCRIPT_SRC.sub(replace, data)


def validate_render(hf: Path) -> None:
    index = hf / "index.html"
    if not index.is_file():
        return
    for match in SCRIPT_SRC.finditer(index.read_bytes()):
        if remote_gsap(match[3]):
            raise ValueError(
                "Composição usa GSAP remoto. Recompile para instalar a cópia local."
            )
        if match[3] in (b"assets/gsap.min.js", b"./assets/gsap.min.js"):
            target = asset(hf, RELATIVE_URL)
            if (
                target.is_symlink()
                or not target.is_file()
                or hashlib.sha256(target.read_bytes()).hexdigest() != SHA256
            ):
                raise ValueError(
                    "GSAP local ausente ou inválido. Recompile a composição."
                )
