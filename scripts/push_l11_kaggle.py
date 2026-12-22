"""Submit the Flyboard L11 notebook privately to Kaggle (T4, run on push)."""
import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from train.fly_l11_kaggle import L9_KERNEL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", default=os.environ.get("KAGGLE_USERNAME"),
                        help="Kaggle username (defaults to KAGGLE_USERNAME)")
    parser.add_argument("--l9-source", default=L9_KERNEL, help="Accessible L9 source notebook owner/slug")
    parser.add_argument("--resume-dataset", help="Private dataset owner/slug with l11-adapter.zip; skip training")
    args = parser.parse_args()
    if not args.owner:
        parser.error("set KAGGLE_USERNAME or specify --owner")
    cli = shutil.which("kaggle")
    if not cli:
        parser.error("install Kaggle CLI 2.x and add it to PATH")
    notebook = Path(__file__).resolve().parents[1] / "notebooks/kaggle_l11.ipynb"
    metadata = {
        "id": f"{args.owner}/flyboard-l11-next-step" + ("-resume" if args.resume_dataset else ""),
        "title": "Flyboard L11 Next Step" + (" Resume" if args.resume_dataset else ""),
        "code_file": notebook.name,
        "language": "python",
        "kernel_type": "notebook",
        "is_private": True,
        "enable_gpu": True,
        "enable_tpu": False,
        "enable_internet": True,
        "dataset_sources": [args.resume_dataset] if args.resume_dataset else [],
        "competition_sources": [],
        "kernel_sources": [] if args.resume_dataset else [args.l9_source],
    }
    with TemporaryDirectory(prefix="flyboard-l11-kaggle-") as staging:
        path = Path(staging)
        shutil.copyfile(notebook, path / notebook.name)
        (path / "kernel-metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        env = os.environ.copy()
        if env.get("KAGGLE_KEY", "").startswith("KGAT_"):
            env.setdefault("KAGGLE_API_TOKEN", env.pop("KAGGLE_KEY"))
        subprocess.run([cli, "kernels", "push", "-p", staging, "--accelerator", "NvidiaTeslaT4", "-t", "32400"],
                       env=env, check=True)


if __name__ == "__main__":
    main()
