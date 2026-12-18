"""Fetch and verify the immutable sentiment model bundle."""

import argparse
import errno
import hashlib
import json
import re
import tempfile
from pathlib import Path
from urllib.request import urlopen

MODEL_FILE = "onnx/model.onnx"
FILES = (MODEL_FILE, "config.json", "tokenizer_config.json", "vocab.txt")
CHUNK_BYTES = 1024 * 1024
MAX_ARTIFACT_BYTES = 300 * 1024 * 1024


class BundleError(ValueError):
    """A manifest or artifact is missing, unsupported, or inconsistent."""


def load_manifest(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    source = manifest["source"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", source["repository"]) or not re.fullmatch(
        r"[a-f0-9]{40}", source["revision"]
    ):
        raise BundleError("The model source must name a pinned Hugging Face revision.")
    if set(manifest["artifacts"]) != set(FILES) or set(manifest["artifact_bytes"]) != set(FILES):
        raise BundleError("The manifest does not describe the four required artifacts.")
    for name in FILES:
        size = manifest["artifact_bytes"][name]
        if (
            type(size) is not int
            or not 0 < size <= MAX_ARTIFACT_BYTES
            or not re.fullmatch(r"[a-f0-9]{64}", manifest["artifacts"][name])
        ):
            raise BundleError(f"Invalid artifact metadata for {name}.")
    return manifest


def verify_bundle(directory: Path, manifest: dict) -> None:
    """Check file type, exact size, and SHA-256 before the runtime opens anything."""
    root = directory.resolve()
    for name in FILES:
        artifact = root / name
        if not artifact.resolve().is_relative_to(root) or not artifact.is_file():
            raise BundleError(f"Missing or unsafe artifact path for {name}.")
        if artifact.stat().st_size != manifest["artifact_bytes"][name]:
            raise BundleError(f"Unexpected byte count for {name}.")
        with artifact.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != manifest["artifacts"][name]:
            raise BundleError(f"SHA-256 mismatch for {name}.")


def _write_artifact(stream, path: Path, limit: int) -> None:
    with path.open("xb") as output:
        remaining = limit
        while chunk := stream.read(min(CHUNK_BYTES, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise BundleError(f"Upstream artifact exceeds its pinned size: {path.name}.")
            output.write(chunk)
        if remaining:
            raise BundleError(f"Incomplete upstream artifact: {path.name}.")


def fetch_bundle(destination: Path, manifest: dict, model_file: Path | None = None) -> None:
    """Publish a complete bundle atomically after verification."""
    if destination.exists():
        verify_bundle(destination, manifest)
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    source = manifest["source"]
    base_url = f"https://huggingface.co/{source['repository']}/resolve/{source['revision']}"
    with tempfile.TemporaryDirectory(prefix=".relay-bundle-", dir=destination.parent) as staging:
        candidate = Path(staging) / "bundle"
        (candidate / "onnx").mkdir(parents=True)
        for name in FILES:
            if name == MODEL_FILE and model_file is not None:
                with model_file.open("rb") as stream:
                    _write_artifact(stream, candidate / name, manifest["artifact_bytes"][name])
            else:
                with urlopen(f"{base_url}/{name}", timeout=30) as stream:
                    _write_artifact(stream, candidate / name, manifest["artifact_bytes"][name])
        verify_bundle(candidate, manifest)
        try:
            candidate.rename(destination)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            verify_bundle(destination, manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("fixtures/sentiment/manifest.json"))
    parser.add_argument("--dest", required=True, type=Path)
    parser.add_argument("--model-file", type=Path, help="Reuse a local ONNX file after verifying it.")
    arguments = parser.parse_args()
    try:
        fetch_bundle(arguments.dest, load_manifest(arguments.manifest), arguments.model_file)
    except (BundleError, OSError) as error:
        parser.exit(1, f"Bundle setup failed: {error}\n")
    print(f"Verified model bundle at {arguments.dest}")


if __name__ == "__main__":
    main()
