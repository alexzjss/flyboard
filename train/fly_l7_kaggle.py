"""Run the L7 FP32 curriculum and self-export in a private Kaggle T4 notebook."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

LLAMA = "b13562"
NAMES = ("flyboard-Q4_K_M.gguf", "flyboard-Q5_K_M.gguf", "mmproj-flyboard-f16.gguf")
PROFILES = {"l7": (2560, 640), "l8": (3840, 960), "l9": (3840, 960), "l10": (5440, 1360),
            "l2v1": (3200, 800), "l2v2": (12800, 1000)}
VISUAL_ADAPTER = "flyboard-l2v1-lora-f16.gguf"


def run(*args, **kwargs):
    subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def module(name, *args):
    run(sys.executable, "-m", name, *args)


def train(work, output, adapter, curriculum):
    import torch

    assert torch.cuda.is_available() and "T4" in torch.cuda.get_device_name(0)
    print(torch.__version__, torch.cuda.get_device_name(0), torch.cuda.device_count(), flush=True)
    data = work / "fly-data"
    module("playwright", "install", "--with-deps", "chromium")
    count, steps = PROFILES[curriculum]
    module("train.fly_data", "--output", data, "--seed", "42", "--curriculum", curriculum,
           "--count", count, "--calibration-count", "0", "--test-count", "0")
    rows = [json.loads(line) for line in (data / "train.jsonl").read_text().splitlines()]
    counts = {mode: sum(row["mode"] == mode for row in rows) for mode in sorted({r["mode"] for r in rows})}
    counts["ground_present"] = sum(row.get("bbox") is not None for row in rows)
    del rows
    began = time.monotonic()
    with (output / "fly-training.jsonl").open("w", encoding="utf-8") as stream:
        command = [sys.executable, "-m", "train.fly_sft", "--config", "configs/kaggle-0.8b.json",
                   "--steps", str(steps), "--data", str(data / "train.jsonl"), "--output", str(adapter)]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
            for line in process.stdout:
                print(line, end="", flush=True)
                if line.startswith('{"step":'):
                    stream.write(line)
                    stream.flush()
            if process.wait():
                raise subprocess.CalledProcessError(process.returncode, command)
    training_seconds = round(time.monotonic() - began, 2)
    shutil.make_archive(str(output / "fly-sft"), "zip", adapter)
    summary = {"training_seconds": training_seconds, "counts": counts, "llama_cpp": LLAMA,
               "device": torch.cuda.get_device_name(0),
               "config": json.loads((adapter / "flyboard_config.json").read_text())}
    if curriculum in {"l2v1", "l2v2"}:
        summary["visual_only"] = True
        if curriculum == "l2v2":
            summary["visual_adapter_name"] = "flyboard-l2v2-lora-f16.gguf"
    summary_path = output / "fly-run.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Training time: {training_seconds}s", flush=True)
    return summary


def export_ggufs(work, output, adapter, summary, start):
    export = work / "fly-export"
    llama = work / "llama.cpp"
    module("export.gguf", "--adapter", adapter, "--output", export, "--merge-only")
    run("git", "clone", "--branch", LLAMA, "--depth", "1", "https://github.com/ggml-org/llama.cpp.git", llama)
    archive = work / "llama.tar.gz"
    urllib.request.urlretrieve(
        f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA}/llama-{LLAMA}-bin-ubuntu-x64.tar.gz",
        archive,
    )
    run("tar", "-xzf", archive, "-C", work)
    converter = work / "converter"
    module("uv", "venv", "--python", "3.12", converter)
    python = converter / "bin/python"
    module("uv", "pip", "install", "--python", python, "-r",
           llama / "requirements/requirements-convert_hf_to_gguf.txt")
    run(python, "-c", "import importlib.util; assert importlib.util.find_spec('tensorflow') is None")
    merged = export / "merged-hf"
    f16 = export / "flyboard-f16.gguf"
    convert = llama / "convert_hf_to_gguf.py"
    run(python, convert, merged, "--outfile", f16, "--outtype", "f16", "--no-mtp")
    run(python, convert, merged, "--outfile", output / NAMES[2], "--outtype", "f16", "--mmproj")
    for quant, name in zip(("Q4_K_M", "Q5_K_M"), NAMES[:2]):
        run(work / f"llama-{LLAMA}/llama-quantize", f16, output / name, quant)
    names = NAMES
    if summary.get("visual_only"):
        name = summary.get("visual_adapter_name", VISUAL_ADAPTER)
        text_config = work / "text-config"
        text_config.mkdir()
        config = json.loads((merged / "config.json").read_text())["text_config"]
        config["architectures"] = ["Qwen3_5TextModel"]
        (text_config / "config.json").write_text(json.dumps(config))
        run(python, llama / "convert_lora_to_gguf.py", "--base", text_config,
            "--outfile", output / name, "--outtype", "f16", adapter)
        names += (name,)
    summary.update(total_seconds=round(time.monotonic() - start, 2), artifacts={})
    for name in names:
        path = output / name
        with path.open("rb") as stream:
            summary["artifacts"][name] = {"bytes": path.stat().st_size,
                                           "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    (output / "fly-run.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(summary, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--curriculum", choices=PROFILES, default="l7")
    parser.add_argument("--resume-export", type=Path, help="Output directory from a completed training run")
    args = parser.parse_args()
    start = time.monotonic()
    work = Path("/kaggle/temp")
    work.mkdir(exist_ok=True)
    output = Path("/kaggle/working")
    module("pip", "uninstall", "--yes", "torchao")
    module("pip", "install", "-e", ".[train]", "uv")
    with tempfile.TemporaryDirectory(prefix="fly-l7-", dir=work) as directory:
        scratch = work / directory
        adapter = scratch / "fly-sft"
        if source := args.resume_export:
            if (source / "fly-sft").is_dir():
                shutil.copytree(source / "fly-sft", adapter)
            else:
                shutil.unpack_archive(source / "fly-sft.zip", adapter)
            summary = json.loads((source / "fly-run.json").read_text())
            source_log = source / "fly-training.jsonl"
            output_log = output / source_log.name
            if not output_log.exists() or not source_log.samefile(output_log):
                shutil.copyfile(source_log, output_log)
        else:
            summary = train(scratch, output, adapter, args.curriculum)
        export_ggufs(scratch, output, adapter, summary, start)


if __name__ == "__main__":
    main()
