#!/usr/bin/env python3
"""Download the local model artifacts used by the runtime, with SHA-256 verification.

Every artifact is a single file, so the check is exact and the second run is a no-op. The default
set is what the app runs: the Flyboard L9 GGUF and projector (v0.1.0 release assets) and the
faster-whisper small STT model. ``--all`` adds the base Holo 3.1 quant and whisper.cpp model.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from tempfile import TemporaryDirectory
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CHUNK = 1024 * 1024
VISION_DATASET = "alexdejesussantana/flyboard-l2v2-gguf"
VISION_FILES = {
    "flyboard-Q4_K_M.gguf": "flyboard-l2v2-Q4_K_M.gguf",
    "mmproj-flyboard-f16.gguf": "flyboard-l2v2-mmproj-f16.gguf",
}


@dataclass(frozen=True)
class ModelFile:
    key: str
    url: str
    path: str
    sha256: str
    size: int
    description: str
    default: bool = True


MODELS = (
    ModelFile(
        key="flyboard-l9",
        url="https://github.com/alexzjss/flyboard/releases/download/v0.1.0/flyboard-l9-Q4_K_M.gguf",
        path="flyboard/flyboard-l9-Q4_K_M.gguf",
        sha256="ed00156d16981b9752d2012c5c87f85d3d677adac72f532e60bf251481c76986",
        size=534_707_136,
        description="Flyboard L9 (Holo 3.1 0.8B fine-tune), Q4_K_M GGUF",
    ),
    ModelFile(
        key="flyboard-mmproj",
        url="https://github.com/alexzjss/flyboard/releases/download/v0.1.0/flyboard-l9-mmproj-f16.gguf",
        path="flyboard/flyboard-l9-mmproj-f16.gguf",
        sha256="ff706db120cb1445da2db2761ed700d5d4e9c3d69ab7b967742badf389a56645",
        size=204_986_560,
        description="Flyboard vision projector, F16 GGUF",
    ),
    ModelFile(
        key="fw-small-config",
        url="https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/config.json",
        path="stt/faster-whisper-small/config.json",
        sha256="b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828",
        size=2370,
        description="faster-whisper small (STT), config.json",
    ),
    ModelFile(
        key="fw-small-model",
        url="https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/model.bin",
        path="stt/faster-whisper-small/model.bin",
        sha256="3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
        size=483_546_902,
        description="faster-whisper small (STT), model.bin",
    ),
    ModelFile(
        key="fw-small-tokenizer",
        url="https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/tokenizer.json",
        path="stt/faster-whisper-small/tokenizer.json",
        sha256="fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
        size=2_203_239,
        description="faster-whisper small (STT), tokenizer.json",
    ),
    ModelFile(
        key="fw-small-vocabulary",
        url="https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/vocabulary.txt",
        path="stt/faster-whisper-small/vocabulary.txt",
        sha256="34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
        size=459_861,
        description="faster-whisper small (STT), vocabulary.txt",
    ),
    ModelFile(
        key="holo-q4km",
        url=("https://huggingface.co/mradermacher/Holo-3.1-0.8B-GGUF/resolve/"
             "a78bdf3064781ab564fcc7e189bd49765809820b/Holo-3.1-0.8B.Q4_K_M.gguf"),
        path="holo-3.1-0.8b/Holo-3.1-0.8B.Q4_K_M.gguf",
        sha256="b591d94d48d425170057668d35531db1f5556384f41b172009656b58b110df15",
        size=672_330_784,
        description="Holo 3.1 0.8B language model, Q4_K_M GGUF",
        default=False,
    ),
    ModelFile(
        key="holo-mmproj",
        url=("https://huggingface.co/mradermacher/Holo-3.1-0.8B-GGUF/resolve/"
             "a78bdf3064781ab564fcc7e189bd49765809820b/Holo-3.1-0.8B.mmproj-f16.gguf"),
        path="holo-3.1-0.8b/Holo-3.1-0.8B.mmproj-f16.gguf",
        sha256="e1df4bc8a7b5f560c22ecdd1d0f3ba78ade62fb37c965b4020b805df1a5231c7",
        size=204_987_776,
        description="Holo 3.1 vision projector, F16 GGUF",
        default=False,
    ),
    ModelFile(
        key="whisper-small",
        url=("https://huggingface.co/ggerganov/whisper.cpp/resolve/"
             "5359861c739e955e79d9a303bcbc70fb988958b1/ggml-small.bin"),
        path="stt/ggml-small.bin",
        sha256="1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
        size=487_601_967,
        description="Whisper small multilingual model for whisper.cpp",
        default=False,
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


def _is_gguf(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 24:
        return False
    with path.open("rb") as handle:
        return handle.read(4) == b"GGUF"


def fetch_vision(model_dir: Path) -> str:
    target = model_dir / "flyboard"
    if all(_is_gguf(target / name) for name in VISION_FILES.values()):
        return "present"
    target.mkdir(parents=True, exist_ok=True)
    cli = Path(sys.executable).with_name("kaggle.exe" if sys.platform == "win32" else "kaggle")
    with TemporaryDirectory(dir=target) as directory:
        subprocess.run([str(cli), "datasets", "download", "-d", VISION_DATASET,
                        "-p", directory, "--unzip"], check=True)
        source = Path(directory)
        if not all(_is_gguf(source / name) for name in VISION_FILES):
            raise RuntimeError("L2v-2 dataset did not provide both GGUF files")
        for source_name, target_name in VISION_FILES.items():
            (source / source_name).replace(target / target_name)
    return "downloaded"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--model-dir", type=Path, default=Path("models"), help="where model files are stored")
    parser.add_argument(
        "--only", action="append", choices=[spec.key for spec in MODELS],
        help="fetch one artifact; repeatable")
    parser.add_argument("--all", action="store_true", help="also fetch the optional base/whisper.cpp artifacts")
    parser.add_argument("--vision-from-kaggle", action="store_true",
                        help="also fetch L2v-2 using an authenticated Kaggle CLI with dataset access")
    parser.add_argument("--list", action="store_true", help="list artifacts and exit")
    args = parser.parse_args(argv)

    if args.only:
        selected = [spec for spec in MODELS if spec.key in args.only]
    else:
        selected = [spec for spec in MODELS if spec.default or args.all]
    if args.list:
        for spec in selected:
            print(f"{spec.key:14} {spec.size / 1_000_000:8.0f} MB  {spec.path}  {spec.description}")
        if args.vision_from_kaggle:
            print(f"L2v-2: private Kaggle dataset {VISION_DATASET}")
        return 0

    try:
        for spec in selected:
            status = fetch_file(spec, args.model_dir)
            print(f"{status:10} {spec.key} -> {args.model_dir / spec.path}")
        if args.vision_from_kaggle:
            print(f"{fetch_vision(args.model_dir):10} L2v-2 -> {args.model_dir / 'flyboard'}")
    except (OSError, RuntimeError, subprocess.CalledProcessError, urllib.error.URLError) as error:
        print(f"failed to fetch models: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
