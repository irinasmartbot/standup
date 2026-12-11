"""Случайные обложки шоу — только явный список, не вся папка «фото».

Источник кадров: съёмка «фото работа». В репозитории это JPEG
`фото/show_01.jpg` … `show_11.jpg` (PNG с рабочего диска VK часто не принимает).

Новый файл в `фото/` в рандом сам не попадает. Чтобы добавить кадр, его нужно
явно вписать в RANDOM_SHOW_COVERS и выложить JPEG.
"""

from __future__ import annotations

import random
from pathlib import Path

RANDOM_SHOW_COVERS = tuple(f"show_{i:02d}.jpg" for i in range(1, 12))
RANDOM_SHOW_COVER_NAMES = frozenset(name.lower() for name in RANDOM_SHOW_COVERS)


def is_random_show_cover_name(name: str | None) -> bool:
    return (name or "").strip().lower() in RANDOM_SHOW_COVER_NAMES


def list_random_show_cover_paths(
    photos_dir: str | Path,
    *,
    max_bytes: int | None = None,
) -> list[Path]:
    directory = Path(photos_dir)
    out: list[Path] = []
    for name in RANDOM_SHOW_COVERS:
        path = directory / name
        if not path.is_file():
            continue
        if max_bytes is not None:
            try:
                if path.stat().st_size > max_bytes:
                    continue
            except OSError:
                continue
        out.append(path)
    return out


def pick_random_show_cover_path(
    photos_dir: str | Path,
    *,
    max_bytes: int | None = None,
) -> Path | None:
    pool = list_random_show_cover_paths(photos_dir, max_bytes=max_bytes)
    if not pool:
        return None
    return random.choice(pool)
