"""Extract the fixed PT-BR benchmark clips from CORAA or Common Voice."""
from __future__ import annotations

import argparse
import csv
import hashlib
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from flyboard.speech.engines import SAMPLE_RATE, wav_bytes

COMMON_VOICE_SHA256 = "1f1561b2e1d20bdfd5380aaa8b9625b99e349e3d29e176498b14639a11bcb4cb"


def common_voice_clips(path: Path, rows: list[dict[str, str]]) -> Iterator[tuple[dict[str, str], bytes]]:
    import pyarrow.parquet as pq

    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != COMMON_VOICE_SHA256:
        raise ValueError("Common Voice Parquet has the wrong SHA-256")
    pending = {row["source"]: row for row in rows}
    for batch in pq.ParquetFile(path).iter_batches(batch_size=128, columns=["audio", "sentence", "variant"]):
        for item in batch.to_pylist():
            audio = item["audio"]
            source = audio["path"]
            if source in pending:
                row = pending.pop(source)
                if item["variant"] != "Portuguese (Brasil)" or item["sentence"] != row["text"]:
                    raise ValueError(f"{source}: variant or reference text does not match the manifest")
                yield row, audio["bytes"]
        if not pending:
            return
    raise ValueError(f"Common Voice recordings missing: {', '.join(pending)}")


def coraa_clips(path: Path, rows: list[dict[str, str]]) -> Iterator[tuple[dict[str, str], bytes]]:
    with ZipFile(path) as archive:
        for row in rows:
            yield row, archive.read(row["source"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="CORAA v1.1 test.zip or the pinned Common Voice Parquet")
    parser.add_argument("output", type=Path)
    parser.add_argument("--read", action="store_true", help="Prepare the Common Voice read-speech corpus")
    args = parser.parse_args()
    import av

    manifest = Path(__file__).with_name("fixtures") / ("common_voice_ptbr.tsv" if args.read else "coraa.tsv")
    args.output.mkdir(parents=True, exist_ok=True)
    with manifest.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    clips = common_voice_clips(args.archive, rows) if args.read else coraa_clips(args.archive, rows)
    for row, audio in clips:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        pcm = bytearray()
        with av.open(BytesIO(audio)) as source:
            for frame in source.decode(audio=0):
                for converted in resampler.resample(frame):
                    pcm.extend(converted.to_ndarray().astype("<i2", copy=False).tobytes())
            for converted in resampler.resample(None):
                pcm.extend(converted.to_ndarray().astype("<i2", copy=False).tobytes())
        if not pcm or len(pcm) > SAMPLE_RATE * 2 * 5:
            parser.error(f"{row['source']}: expected between 0 and 5 seconds")
        (args.output / row["wav"]).write_bytes(wav_bytes(pcm))
    (args.output / "manifest.tsv").write_bytes(manifest.read_bytes())


if __name__ == "__main__":
    main()
