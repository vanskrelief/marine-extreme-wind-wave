"""Reject truncated cached Blosc payloads before they reach the native decoder."""
from pathlib import Path
import json
import struct
from threading import Lock
from uuid import uuid4


def check_blosc_payload(payload):
    view = memoryview(payload).cast("B")
    if len(view) < 16:
        raise OSError("Incomplete Blosc header")
    compressed_bytes = struct.unpack_from("<I", view, 12)[0]
    if compressed_bytes != len(view):
        raise OSError(f"Incomplete Blosc payload: expected {compressed_bytes}, got {len(view)}")


def install_decode_guard():
    from zarr.codecs.blosc import BloscCodec
    original = BloscCodec._decode_sync
    if getattr(original, "_edh_length_guard", False):
        return

    native_decode_lock = Lock()

    def checked(self, chunk_bytes, chunk_spec):
        check_blosc_payload(chunk_bytes.as_numpy_array())
        with native_decode_lock:
            return original(self, chunk_bytes, chunk_spec)

    checked._edh_length_guard = True
    BloscCodec._decode_sync = checked


def quarantine_truncated_cache(cache_root, evidence_root):
    cache_root, evidence_root = Path(cache_root).resolve(), Path(evidence_root).resolve()
    rejected = []
    for path in cache_root.rglob("*"):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            header = stream.read(16)
        if len(header) < 16:
            continue
        version, _, _, typesize, raw_bytes, _, compressed_bytes = struct.unpack("<BBBBIII", header)
        if version not in (1, 2) or typesize not in (4, 8) or raw_bytes <= 0 or compressed_bytes < 16:
            continue
        if compressed_bytes == path.stat().st_size:
            continue
        target = evidence_root / (path.name + "." + uuid4().hex + ".partial")
        if not path.resolve().is_relative_to(cache_root) or not target.resolve().is_relative_to(evidence_root):
            raise ValueError("Cache quarantine escaped its designated directories")
        target.parent.mkdir(parents=True, exist_ok=True)
        row = {"original_path": str(path), "quarantined_path": str(target),
               "actual_bytes": path.stat().st_size, "expected_bytes": compressed_bytes}
        path.replace(target)
        rejected.append(row)
    if rejected:
        report = evidence_root / ("quarantine_" + uuid4().hex + ".json")
        report.write_text(json.dumps(rejected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rejected
