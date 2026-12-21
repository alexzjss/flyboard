"""Extract the fixed, short PT-BR benchmark clips from the CORAA v1.1 test ZIP."""
from __future__ import annotations

import argparse
import csv
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from flyboard.speech.engines import SAMPLE_RATE, wav_bytes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="CORAA v1.1 test.zip")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    import av

    manifest = Path(__file__).with_name("fixtures") / "coraa.tsv"
    args.output.mkdir(parents=True, exist_ok=True)
    with manifest.open(encoding="utf-8", newline="") as file, ZipFile(args.archive) as archive:
        for row in csv.DictReader(file, delimiter="\t"):
            resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            pcm = bytearray()
            with av.open(BytesIO(archive.read(row["source"]))) as source:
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
