"""Run the B2 CUDA matrix in a Kaggle T4 notebook from the Flyboard checkout."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CORPORA = {
    "coraa": (
        "gabrielrstan/CORAA-v1.1/resolve/719c91226a79f5f9a8984145f15f29626eabc29a/test.zip",
        "4dd6cb9e658c83e45496058dbae8f08ade55eafe1ae617094000f6ef042f7238",
    ),
    "common-voice": (
        (
            "lgris/common_voice_13_0_pt_pseudo_labelled/resolve/"
            "7b4e623aca631c292791d9a88cd9620ffc4288e4/pt/test-00000-of-00001.parquet"
        ),
        "1f1561b2e1d20bdfd5380aaa8b9625b99e349e3d29e176498b14639a11bcb4cb",
    ),
}
BENCHMARK_ARGS = ["--device", "cuda", "--gpu-index", "0", "--realtime", "--threads", "4", "--details"]


def run(*args: str, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def download(url: str, destination: Path) -> None:
    run("curl", "-fsSL", "--retry", "3", f"{url}?download=true", "-o", str(destination))


def prepare_corpus(name: str, workspace: Path) -> Path:
    asset, checksum = CORPORA[name]
    archive = workspace / asset.rsplit("/", 1)[1]
    download(f"https://huggingface.co/datasets/{asset}", archive)
    digest = hashlib.sha256()
    with archive.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != checksum:
        raise RuntimeError(f"{archive.name}: wrong SHA-256")
    corpus = workspace / name
    mode = ["--read"] if name == "common-voice" else []
    run(sys.executable, "-m", "flyboard.speech.prepare_corpus", *mode, str(archive), str(corpus))
    return corpus


def faster_model(workspace: Path) -> Path:
    faster = workspace / "fw-turbo"
    faster.mkdir(exist_ok=True)
    fw_url = (
        "https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo"
        "/resolve/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
    )
    for name in ("config.json", "tokenizer.json", "preprocessor_config.json", "vocabulary.json", "model.bin"):
        download(f"{fw_url}/{name}", faster / name)
    return faster


def cpp_model(workspace: Path) -> Path:
    cpp = workspace / "ggml-large-v3-turbo-q8_0.bin"
    cpp_url = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1"
    download(f"{cpp_url}/{cpp.name}", cpp)
    return cpp


def build_server(workspace: Path, results: Path) -> Path:
    source = workspace / "whisper.cpp"
    build = str(workspace / "whisper-build")
    with (results / "build.log").open("w") as log:
        options = {"stdout": log, "stderr": subprocess.STDOUT}
        if not (source / ".git").is_dir():
            run("git", "clone", "--depth", "1", "--branch", "v1.8.2", "https://github.com/ggml-org/whisper.cpp",
                str(source), **options)
        run("cmake", "-S", str(source), "-B", build, "-DGGML_CUDA=ON", "-DCMAKE_CUDA_ARCHITECTURES=75",
            "-DGGML_CUDA_NO_VMM=ON", "-DCMAKE_BUILD_TYPE=Release", **options)
        run("cmake", "--build", build, "--config", "Release", "-j", "4", "--target", "whisper-server", **options)
    return Path(build) / "bin" / "whisper-server"


def measure(name: str, corpus: Path, model: Path, results: Path, *options: str) -> None:
    print(f"Starting {name} on {corpus.name}", flush=True)
    stem = f"{name}-{corpus.name}"
    output, log = results / f"{stem}.json", results / f"{stem}.log"
    with output.open("w") as stdout, log.open("w") as stderr:
        run(sys.executable, "-m", "flyboard.speech.benchmark", str(corpus), "--model", str(model),
            *BENCHMARK_ARGS, *options, stdout=stdout, stderr=stderr)
    metrics = json.loads(output.read_text())
    if "--cpp-server" in options and "using CUDA0 backend" not in log.read_text(errors="replace"):
        raise RuntimeError(f"whisper.cpp did not select CUDA0; see {log}")
    print(json.dumps({key: value for key, value in metrics.items() if key != "samples"}), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=("faster-whisper", "whisper.cpp"), help="Run just one engine")
    args = parser.parse_args()
    run_cpp = args.only != "faster-whisper"
    run_fw = args.only != "whisper.cpp"
    workspace = Path("/kaggle/temp/flyboard-b2")
    results = Path("/kaggle/working/flyboard-b2-results")
    workspace.mkdir(parents=True, exist_ok=True)
    results.mkdir(parents=True, exist_ok=True)
    os.environ["CUDA_VISIBLE_DEVICES"] = "0"
    with (results / "hardware.txt").open("w") as hardware:
        run("nvidia-smi", stdout=hardware)
        run("nvcc", "--version", stdout=hardware)
        run("lscpu", stdout=hardware)
        run("git", "rev-parse", "HEAD", stdout=hardware)
        run(sys.executable, "-m", "pip", "show", "faster-whisper", "ctranslate2", "av", stdout=hardware)
    gpu = run("nvidia-smi", "-i", "0", "--query-gpu=name", "--format=csv,noheader", capture_output=True, text=True)
    if "T4" not in gpu.stdout:
        raise RuntimeError(f"Expected a T4, found {gpu.stdout.strip()}")

    with ThreadPoolExecutor(max_workers=5) as pool:
        building = pool.submit(build_server, workspace, results) if run_cpp else None
        cpp_download = pool.submit(cpp_model, workspace) if run_cpp else None
        fw_download = pool.submit(faster_model, workspace) if run_fw else None
        preparing = [pool.submit(prepare_corpus, name, workspace) for name in CORPORA]
        corpora = [job.result() for job in preparing]
    if fw_download is not None:
        faster = fw_download.result()
        for precision in ("float16", "int8_float16"):
            for corpus in corpora:
                measure(f"fw-turbo-{precision}", corpus, faster, results, "--compute-type", precision)
    if building is not None and cpp_download is not None:
        cpp, model = building.result(), cpp_download.result()
        for corpus in corpora:
            measure("cpp-turbo-full", corpus, model, results, "--cpp-server", str(cpp),
                    "--full-audio-ctx", "--cpp-port", "0")


if __name__ == "__main__":
    main()
