"""Канонический загрузчик весов моделей — единый для всех self-hosted моделей платформы.

Общий фундамент для NLP/vision (телефоны), детекции (видео-локатор), акустики
(аудио-локатор) и будущих моделей Iki. Кэш → доставка из источника → проверка
sha256 (битые/подменённые веса → отказ, fail-closed). Инференс локальный; в проде
источник внутренний (local/minio), интернет — только dev-флагом (§21.5).

Тяжёлые ML-библиотеки сюда не импортируются — модуль только доставляет файлы.
Настройки — через env (IKI_CORE_MODEL_*), чтобы фундамент не тянул конфиги платформ.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class ModelBootstrapError(RuntimeError):
    """Не удалось гарантировать готовую проверенную модель (fail-closed)."""


def _cache_dir() -> Path:
    return Path(os.environ.get("IKI_CORE_MODEL_CACHE", str(Path.home() / ".iki" / "models")))


def _source_name() -> str:
    return os.environ.get("IKI_CORE_MODEL_SOURCE", "local")


def _auto_download() -> bool:
    return os.environ.get("IKI_CORE_MODEL_AUTODL", "1") == "1"


def _allow_internet() -> bool:
    return os.environ.get("IKI_CORE_MODEL_INTERNET", "0") == "1"


@dataclass(frozen=True)
class ModelFile:
    filename: str
    sha256: str = ""


@dataclass(frozen=True)
class ModelArtifact:
    name: str
    version: str
    files: tuple[ModelFile, ...]
    source_ref: str = ""
    backend: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    def cache_subdir(self) -> str:
        return f"{self.name}/{self.version}"


class ModelSource(Protocol):
    def fetch(self, artifact: ModelArtifact, file: ModelFile, dest_dir: Path) -> Path: ...


class LocalDirModelSource:
    def __init__(self, base_dir: str | Path) -> None:
        self._base = Path(base_dir)

    def fetch(self, artifact: ModelArtifact, file: ModelFile, dest_dir: Path) -> Path:
        src = self._base / artifact.cache_subdir() / file.filename
        if not src.is_file():
            raise ModelBootstrapError(f"local model source missing {src}")
        dest = dest_dir / file.filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        return dest


class MinioModelSource:
    def __init__(self, *, endpoint: str, access_key: str, secret_key: str, bucket: str, secure: bool = False) -> None:
        self._cfg = (endpoint, access_key, secret_key, bucket, secure)
        self._client = None

    def _ensure(self):
        if self._client is None:
            from minio import Minio

            e, a, s, _b, sec = self._cfg
            self._client = Minio(e, access_key=a, secret_key=s, secure=sec)
        return self._client

    def fetch(self, artifact: ModelArtifact, file: ModelFile, dest_dir: Path) -> Path:
        client = self._ensure()
        dest = dest_dir / file.filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        client.fget_object(self._cfg[3], f"{artifact.cache_subdir()}/{file.filename}", str(dest))
        return dest


class HttpModelSource:
    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    def fetch(self, artifact: ModelArtifact, file: ModelFile, dest_dir: Path) -> Path:
        import urllib.request

        url = f"{self._base}/{artifact.source_ref or artifact.name}/{file.filename}"
        dest = dest_dir / file.filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url) as resp, open(dest, "wb") as out:  # noqa: S310 (dev-only)
            shutil.copyfileobj(resp, out)
        return dest


def build_source() -> ModelSource:
    src = _source_name()
    if src == "local":
        return LocalDirModelSource(_cache_dir() / "_mirror")
    if src == "minio":
        return MinioModelSource(
            endpoint=os.environ.get("IKI_MINIO_ENDPOINT", "localhost:9000"),
            access_key=os.environ.get("IKI_MINIO_ACCESS", "iki"),
            secret_key=os.environ.get("IKI_MINIO_SECRET", "iki"),
            bucket=os.environ.get("IKI_MINIO_BUCKET", "iki-models"))
    if src == "http":
        if not _allow_internet():
            raise ModelBootstrapError(
                "model source 'http' requires IKI_CORE_MODEL_INTERNET=1 (internet egress off "
                "by default; use local/minio in prod, http only in dev)")
        return HttpModelSource(os.environ.get("IKI_CORE_MODEL_URL", "https://example.invalid"))
    raise ModelBootstrapError(f"unknown model source {src!r}")


def sha256_of(path: Path, *, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _require_hash() -> bool:
    return os.environ.get("IKI_CORE_MODEL_REQUIRE_HASH", "0") == "1"


def _verify(path: Path, expected: str) -> None:
    if not expected:
        # Пустой sha256 в манифесте (dev/до подготовки зеркала). В prod включите
        # IKI_CORE_MODEL_REQUIRE_HASH=1 — тогда отсутствие хэша = отказ (fail-closed),
        # чтобы «проверка целостности» не была тихим no-op для незаполненного манифеста.
        if _require_hash():
            raise ModelBootstrapError(
                f"{path.name}: manifest has no sha256 and IKI_CORE_MODEL_REQUIRE_HASH=1 "
                "(integrity check required in prod — populate hashes when seeding the mirror)")
        return
    if sha256_of(path) != expected:
        raise ModelBootstrapError(f"sha256 mismatch for {path.name} (tampered/corrupted — fail-closed)")


def ensure_artifact(artifact: ModelArtifact, *, source: ModelSource | None = None) -> Path:
    src = source or build_source()
    dest_dir = _cache_dir() / artifact.cache_subdir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    for file in artifact.files:
        target = dest_dir / file.filename
        if target.is_file():
            try:
                _verify(target, file.sha256)
                continue
            except ModelBootstrapError:
                target.unlink(missing_ok=True)
        if not _auto_download():
            raise ModelBootstrapError(f"missing {file.filename} and IKI_CORE_MODEL_AUTODL=0")
        _verify(src.fetch(artifact, file, dest_dir), file.sha256)
    return dest_dir


def load_manifest(path: str | Path | None = None) -> list[ModelArtifact]:
    manifest_path = Path(path) if path else Path(__file__).with_name("manifest.json")
    data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    return [
        ModelArtifact(
            name=i["name"], version=i["version"],
            files=tuple(ModelFile(f["filename"], f.get("sha256", "")) for f in i.get("files", [])),
            source_ref=i.get("source_ref", ""), backend=i.get("backend", ""),
            tags=tuple(i.get("tags", [])))
        for i in data.get("models", [])
    ]


def bootstrap_models(*, source: ModelSource | None = None, required_backends: set[str] | None = None) -> dict[str, Path]:
    src = source or build_source()
    out: dict[str, Path] = {}
    for a in load_manifest():
        if required_backends is not None and a.backend and a.backend not in required_backends:
            continue
        out[a.name] = ensure_artifact(a, source=src)
    return out
