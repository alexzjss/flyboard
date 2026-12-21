#!/usr/bin/env python3
"""Download the local model artifacts used by the runtime, with SHA-256 verification.

The default set is intentionally made of single files so the check is exact and the second run is
a no-op. The GGUF files are the community static quant of the public Holo 3.1 0.8B checkpoint;
project-specific fine-tunes can replace the URL/hash in ``MODELS`` without changing the fetcher.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CHUNK = 1024 * 1024


@dataclass(frozen=True)
class ModelFile:
    key: str
    url: str
    path: str
    sha256: str
    size: int
    description: str


MODELS = (
    ModelFile(
        key="holo-q4km",
        url=("https://huggingface.co/mradermacher/Holo-3.1-0.8B-GGUF/resolve/"
             "a78bdf3064781ab564fcc7e189bd49765809820b/Holo-3.1-0.8B.Q4_K_M.gguf"),
        path="holo-3.1-0.8b/Holo-3.1-0.8B.Q4_K_M.gguf",
        sha256="b591d94d48d425170057668d35531db1f5556384f41b172009656b58b110df15",
        size=672_330_784,
        description="Holo 3.1 0.8B language model, Q4_K_M GGUF",
    ),
    ModelFile(
        key="holo-mmproj",
        url=("https://huggingface.co/mradermacher/Holo-3.1-0.8B-GGUF/resolve/"
             "a78bdf3064781ab564fcc7e189bd49765809820b/Holo-3.1-0.8B.mmproj-f16.gguf"),
        path="holo-3.1-0.8b/Holo-3.1-0.8B.mmproj-f16.gguf",
        sha256="e1df4bc8a7b5f560c22ecdd1d0f3ba78ade62fb37c965b4020b805df1a5231c7",
        size=204_987_776,
        description="Holo 3.1 vision projector, F16 GGUF",
    ),
    ModelFile(
        key="whisper-small",
        url=("https://huggingface.co/ggerganov/whisper.cpp/resolve/"
             "5359861c739e955e79d9a303bcbc70fb988958b1/ggml-small.bin"),
        path="stt/ggml-small.bin",
        sha256="1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
        size=487_601_967,
        description="Whisper small multilingual model for whisper.cpp",
    ),
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verified(path: Path, spec: ModelFile) -> bool:
    return path.is_file() and path.stat().st_size == spec.size and sha256_file(path) == spec.sha256


def fetch_file(spec: ModelFile, model_dir: Path) -> str:
    target = model_dir / spec.path
    if verified(target, spec):
        return "present"

    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    received = 0
    with urllib.request.urlopen(spec.url) as response, partial.open("wb") as output:
        while chunk := response.read(CHUNK):
            output.write(chunk)
            digest.update(chunk)
            received += len(chunk)

    if received != spec.size:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"{spec.key}: expected {spec.size} bytes, got {received}")
    if digest.hexdigest() != spec.sha256:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"{spec.key}: SHA-256 mismatch after download")
    partial.replace(target)
    return "downloaded"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--model-dir", type=Path, default=Path("models"), help="where model files are stored")
    parser.add_argument(
        "--only", action="append", choices=[spec.key for spec in MODELS],
        help="fetch one artifact; repeatable")
    parser.add_argument("--list", action="store_true", help="list artifacts and exit")
    args = parser.parse_args(argv)

    selected = [spec for spec in MODELS if args.only is None or spec.key in args.only]
    if args.list:
        for spec in selected:
            print(f"{spec.key:14} {spec.size / 1_000_000:8.0f} MB  {spec.path}  {spec.description}")
        return 0

    try:
        for spec in selected:
            status = fetch_file(spec, args.model_dir)
            print(f"{status:10} {spec.key} -> {args.model_dir / spec.path}")
    except (OSError, RuntimeError, urllib.error.URLError) as error:
        print(f"failed to fetch models: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
