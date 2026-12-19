"""Pack one verified model for relayctl. The negative fixture contains no executable graph."""

import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path

from worker.bundle import FILES, MODEL_FILE, load_manifest, verify_bundle


def pack(directory, manifest_file, destination, invalid_onnx=False):
    manifest = load_manifest(manifest_file)
    verify_bundle(directory, manifest)
    data = b"intentionally invalid ONNX fixture for the isolated Stage 6 lab\n"
    if invalid_onnx:
        manifest["artifacts"][MODEL_FILE] = hashlib.sha256(data).hexdigest()
        manifest["artifact_bytes"][MODEL_FILE] = len(data)
    encoded = (json.dumps(manifest, sort_keys=True) + "\n").encode()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(destination, "w", format=tarfile.USTAR_FORMAT) as archive:
        for name in ["manifest.json", *FILES]:
            info = tarfile.TarInfo(name)
            info.mode = 0o640
            path = directory / name
            if name == "manifest.json" or (invalid_onnx and name == MODEL_FILE):
                contents = encoded if name == "manifest.json" else data
                info.size = len(contents)
                archive.addfile(info, io.BytesIO(contents))
            else:
                info.size = path.stat().st_size
                with path.open("rb") as stream:
                    archive.addfile(info, stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--invalid-onnx", action="store_true")
    args = parser.parse_args()
    pack(args.bundle, args.manifest, args.output, args.invalid_onnx)


if __name__ == "__main__":
    main()
