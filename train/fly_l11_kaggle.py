"""Continue the published L9 adapter on L11 with replay, export, and compare on T4."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp

from scripts.fetch_models import MODELS, fetch_file
from train.fly_l11_data import DEFAULT_COUNTS, generate, write_rows
from train.fly_l11_ingest import read_jsonl
from train.fly_l7_kaggle import LLAMA, module, run

L9_KERNEL = "alexdejesussantana/flyboard-l9-fly-sft"
L9_WEIGHTS = "e461dcab98580d14b70d6c9d67a4d64e16f146599f2be336bc134a63d5044439"
OUTPUT_NAME = "flyboard-l11-Q4_K_M.gguf"
URL = "http://127.0.0.1:8091"


def download_llama(work, asset, destination, directory):
    name = f"{asset}.tar.gz"
    archive = work / name
    urllib.request.urlretrieve(f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA}/{name}", archive)
    destination.mkdir(exist_ok=True)
    run("tar", "-xzf", archive, "-C", destination)
    archive.unlink()
    return destination / directory


def export_model(work, adapter, output):
    merge = work / "export"
    source = work / "llama.cpp"
    module("export.gguf", "--adapter", adapter, "--output", merge, "--merge-only")
    run("git", "clone", "--branch", LLAMA, "--depth", "1", "https://github.com/ggml-org/llama.cpp.git", source)
    converter = work / "converter"
    module("uv", "venv", "--python", "3.12", converter)
    python = converter / "bin/python"
    overrides = work / "converter-overrides.txt"
    overrides.write_text("protobuf>=6.31.1,<7\n", encoding="utf-8")
    module("uv", "pip", "install", "--python", python, "--overrides", overrides, "-r",
           source / "requirements/requirements-convert_hf_to_gguf.txt")
    binary = download_llama(work, f"llama-{LLAMA}-bin-ubuntu-x64", work / "cpu", f"llama-{LLAMA}")
    f16 = merge / "l11-f16.gguf"
    run(python, source / "convert_hf_to_gguf.py", merge / "merged-hf", "--outfile", f16,
        "--outtype", "f16", "--no-mtp")
    run(binary / "llama-quantize", f16, output, "Q4_K_M")


@contextmanager
def server(binary, libraries, model, log):
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (str(libraries), env.get("LD_LIBRARY_PATH"))))
    with log.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen([str(binary), "-m", str(model), "--alias", "holo", "--jinja",
                                    "--device", "CUDA0", "-ngl", "99", "-lv", "4", "-c", "4096", "-np", "1",
                                    "--host", "127.0.0.1", "--port", "8091"],
                                   stdout=stream, stderr=subprocess.STDOUT, env=env)
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError(f"llama-server exited with {process.returncode}; see {log}")
                try:
                    with urllib.request.urlopen(URL + "/health", timeout=2) as response:
                        if response.status == 200:
                            break
                except (OSError, urllib.error.URLError):
                    pass
                time.sleep(1)
            else:
                raise RuntimeError(f"llama-server did not become ready; see {log}")
            if not re.search(r"\boffloaded [1-9]\d*/\d+ layers to GPU\b", log.read_text(encoding="utf-8")):
                raise RuntimeError(f"no CUDA offload reported; see {log}")
            yield
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def train(work, output, l9_archive, reviewed=None):
    import torch

    if not torch.cuda.is_available() or "T4" not in torch.cuda.get_device_name(0):
        raise RuntimeError("L11 profile requires a Tesla T4")
    device = torch.cuda.get_device_name(0)
    print(f"{torch.__version__} / {device}", flush=True)
    data = work / "l11"
    data.mkdir()
    subsets = {split: list(generate(split, n)) for split, n in DEFAULT_COUNTS.items()}
    if reviewed:
        rows = [row for _, row in read_jsonl(reviewed)]
        if any((row["source"], row["split"], row["task"]) != ("ingested", "train", "next_step") for row in rows):
            raise ValueError("expected reviewed training JSONL from train.fly_l11_ingest")
        subsets["train"].extend(rows)
    counts = {split: write_rows(data / f"{split}.jsonl", rows) for split, rows in subsets.items()}
    for part in counts.values():
        part.setdefault("ingested", 0)
    adapter = work / "l9-adapter"
    shutil.unpack_archive(l9_archive, adapter)
    with (adapter / "adapter_model.safetensors").open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != L9_WEIGHTS:
        raise ValueError("L9 adapter weights do not match the verified baseline")

    replay = work / "l9"
    module("playwright", "install", "--with-deps", "chromium")
    module("train.fly_data", "--output", replay, "--curriculum", "l9", "--seed", "42",
           "--count", "960", "--calibration-count", "0", "--test-count", "320")
    replay_rows = [row for _, row in read_jsonl(replay / "train.jsonl")]
    shutil.copytree(replay / "images", data / "images")
    with (data / "mix.jsonl").open("w", encoding="utf-8") as stream:
        for row in [*subsets["train"], *replay_rows]:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    config = json.loads(Path("configs/kaggle-0.8b.json").read_text(encoding="utf-8"))
    config.update(lr=0.00005, steps=(len(replay_rows) + len(subsets["train"])) // config["grad_accumulation"])
    profile = work / "profile.json"
    profile.write_text(json.dumps(config), encoding="utf-8")
    summary = {"device": device, "llama_cpp": LLAMA, "dataset": counts, "l9_replay": len(replay_rows),
               "l9_weights_sha256": digest, "config": config}
    (output / "l11-run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2), flush=True)
    l11 = work / "l11-adapter"
    started = time.monotonic()
    module("train.fly_sft", "--config", profile, "--data", data / "mix.jsonl", "--adapter", adapter, "--output", l11)
    shutil.make_archive(str(output / "l11-adapter"), "zip", l11)
    summary["training_seconds"] = round(time.monotonic() - started, 2)
    (output / "l11-run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return l11, data, replay / "test.jsonl"


def resume(work, output, archive):
    adapter, data, replay = work / "l11-adapter", work / "l11", work / "l9"
    if archive.is_dir():
        shutil.copytree(archive, adapter)
        shutil.make_archive(str(output / "l11-adapter"), "zip", adapter)
        artifacts = ()
    else:
        shutil.unpack_archive(archive, adapter)
        artifacts = ((archive, "l11-adapter.zip"),)
    for artifact, name in (*artifacts, (archive.with_name("l11-run.json"), "l11-run.json")):
        target = output / name
        if artifact.is_file() and artifact.resolve() != target.resolve():
            shutil.copyfile(artifact, target)
    data.mkdir()
    for split in ("val", "test"):
        write_rows(data / f"{split}.jsonl", generate(split, DEFAULT_COUNTS[split]))
    module("playwright", "install", "--with-deps", "chromium")
    module("train.fly_data", "--output", replay, "--seed", "42", "--count", "0",
           "--calibration-count", "0", "--test-count", "320")
    return adapter, data, replay / "test.jsonl"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--l9-archive", type=Path, help="fly-sft.zip from the L9 notebook")
    source.add_argument("--resume-export", type=Path, help="Saved l11-adapter.zip or its extracted directory")
    parser.add_argument("--reviewed", type=Path, help="Reviewed training examples from the JSONL ingester")
    args = parser.parse_args()
    if args.resume_export and args.reviewed:
        parser.error("--reviewed requires --l9-archive")
    output = Path("/kaggle/working")
    scratch = Path("/kaggle/temp")
    scratch.mkdir(parents=True, exist_ok=True)
    work = Path(mkdtemp(prefix="l11-run-", dir=scratch))
    module("pip", "uninstall", "--yes", "torchao")
    module("pip", "install", "-e", ".[train]", "uv")

    candidate = output / OUTPUT_NAME
    if args.resume_export:
        adapter, data, regression = resume(work, output, args.resume_export)
    else:
        adapter, data, regression = train(work, output, args.l9_archive, args.reviewed)
    export_model(work, adapter, candidate)
    with candidate.open("rb") as stream:
        print(f"{candidate.name} sha256={hashlib.file_digest(stream, 'sha256').hexdigest()}", flush=True)

    gpu = work / "cuda"
    runtime = f"cudart-llama-{LLAMA}-bin-ubuntu-cuda-12.8-x64"
    libraries = download_llama(work, runtime, gpu, runtime)
    binary = download_llama(work, f"llama-{LLAMA}-bin-ubuntu-cuda-12.8-x64", gpu, f"llama-{LLAMA}") / "llama-server"
    baseline_spec = next(model for model in MODELS if model.key == "flyboard-l9")
    fetch_file(baseline_spec, work)
    before, after = output / "l9-eval.json", output / "l11-eval.json"
    with server(binary, libraries, work / baseline_spec.path, output / "l9-server.log"):
        module("eval.fly_l11", "--data", data, "--regression", regression, "--output", before)
    with server(binary, libraries, candidate, output / "l11-server.log"):
        # A failing model gate is an evaluation result, not an infrastructure failure.
        result = subprocess.run([sys.executable, "-m", "eval.fly_l11", "--data", str(data),
                                 "--regression", str(regression), "--baseline", str(before), "--output", str(after)])
        if result.returncode and not (result.returncode == 1 and after.exists()):
            result.check_returncode()


if __name__ == "__main__":
    main()
