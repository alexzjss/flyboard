import argparse
import subprocess
import sys
from pathlib import Path

from train.common import DEFAULTS, setup


def convert(merged, output, llama_cpp, quantizer):
    converter = llama_cpp / "convert_hf_to_gguf.py"
    f16 = output / "flyboard-f16.gguf"
    mmproj = output / "mmproj-flyboard-f16.gguf"
    subprocess.run([sys.executable, str(converter), str(merged), "--outfile", str(f16),
                    "--outtype", "f16", "--no-mtp"], check=True)
    subprocess.run([sys.executable, str(converter), str(merged), "--outfile", str(mmproj),
                    "--outtype", "f16", "--mmproj"], check=True)
    for quant in ("Q4_K_M", "Q5_K_M"):
        subprocess.run([str(quantizer), str(f16), str(output / f"flyboard-{quant}.gguf"), quant], check=True)


def main():
    parser = argparse.ArgumentParser(description="Merge a Flyboard LoRA and export GGUF")
    parser.add_argument("--adapter", required=True)
    parser.add_argument("--base", default=DEFAULTS["model"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--llama-cpp", type=Path)
    parser.add_argument("--quantizer", type=Path)
    parser.add_argument("--merge-only", action="store_true")
    args = parser.parse_args()
    if not args.merge_only:
        if not args.llama_cpp or not (args.llama_cpp / "convert_hf_to_gguf.py").is_file():
            parser.error("--llama-cpp must point to a llama.cpp checkout")
        if not args.quantizer:
            binary = "llama-quantize.exe" if sys.platform == "win32" else "llama-quantize"
            args.quantizer = args.llama_cpp / "build/bin" / binary
        if not args.quantizer.is_file():
            parser.error("--quantizer must point to llama-quantize")
    model, processor = setup({**DEFAULTS, "model": args.base, "device": "cpu",
                              "precision": "float32"}, adapter=args.adapter)
    merged = args.output / "merged-hf"
    model = model.merge_and_unload(safe_merge=True)
    model.half().save_pretrained(merged)
    processor.save_pretrained(merged)
    print(f"Merged model: {merged}", flush=True)
    if not args.merge_only:
        del model
        convert(merged, args.output, args.llama_cpp.resolve(), args.quantizer.resolve())
        print(f"GGUF: Q4_K_M, Q5_K_M e mmproj-flyboard-f16.gguf em {args.output}")


if __name__ == "__main__":
    main()
