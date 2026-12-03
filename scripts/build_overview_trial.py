"""Build the compact 0.5° map trial from the indexed forecast publication."""

import gzip
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import h5py
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
CYCLE = "2026112606"
RUN_ID = "d873a31aae4b35b5d4d749c9438e2932416a98e5b591cd96285a9e7a69aeb90b"
INDEX = ROOT / "outputs/member_B_expanded_forecasts/cycles.json"
OUTPUT = ROOT / f"assets/map/overview_trials/{CYCLE}-{RUN_ID[:12]}.bin.gz"
FRAME_COUNT = 25
GRID_SHAPE = (361, 720)
DISPLAY_FIELDS = (("u10_speed", "wind_valid", 60), ("hs", "wave_valid", 15))
COLOR_STEPS = 4094
UNAVAILABLE = 0x8000
MISSING = 0xFFFF


def publication_frames():
    entry = json.loads(INDEX.read_bytes())["cycles"][CYCLE]
    manifest_path = (ROOT / entry["manifest_path"]).resolve()
    expected_path = (INDEX.parent / "releases" / RUN_ID / "manifest.json").resolve()
    if entry["run_id"] != RUN_ID or manifest_path != expected_path:
        raise ValueError("The forecast index points to a different release")
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["manifest_sha256"]:
        raise ValueError("The forecast manifest SHA-256 does not match the index")
    manifest = json.loads(raw)
    if manifest["run_id"] != RUN_ID or manifest["status"] != "complete":
        raise ValueError("The forecast manifest is not the completed trial release")
    context = manifest["contexts"][f"expanded-forecast-{CYCLE}"]
    if (context["mode"], context["cycle_id"], context["frame_count"], tuple(context["grid_shape"])) != (
        "forecast", CYCLE, FRAME_COUNT, GRID_SHAPE,
    ):
        raise ValueError("Unexpected forecast context or grid dimensions")
    relative_path = f"{context['path']}/frames.nc"
    return manifest_path.parent / relative_path, manifest["files"][relative_path]


def validate_grid(dataset):
    if (not np.array_equal(dataset["latitude"][:], 90 - 0.5 * np.arange(GRID_SHAPE[0]))
            or not np.array_equal(dataset["longitude"][:], 0.5 * np.arange(GRID_SHAPE[1]))
            or dataset["domain_covered"].shape != GRID_SHAPE
            or not np.all(dataset["domain_covered"][:] == 1)):
        raise ValueError("Expected the complete regular global half-degree grid")
    hours = dataset["valid_time"]
    if (hours.attrs.get("units") != "hours since 2026-11-26 06:00:00"
            or hours.attrs.get("calendar") != "proleptic_gregorian"
            or not np.array_equal(hours[:], 3 * np.arange(FRAME_COUNT))):
        raise ValueError("Expected 25 three-hour frames starting at 2026-11-26T06:00Z")
    names = ["analysis_valid", *(name for variable, validity, _ in DISPLAY_FIELDS for name in (variable, validity))]
    if any(dataset[name].shape != (FRAME_COUNT, *GRID_SHAPE) for name in names):
        raise ValueError("The published physical fields and masks must cover all frames")


def encode_field(values, valid, analysis_valid, cap):
    usable = (valid == 1) & np.isfinite(values)
    encoded = np.full(GRID_SHAPE, MISSING, dtype="<u2")
    colors = np.rint(np.clip(values[usable] / cap, 0, 1) * COLOR_STEPS).astype("<u2")
    colors[~analysis_valid[usable]] |= UNAVAILABLE
    encoded[usable] = colors
    return encoded.tobytes(order="C")


def main():
    source, expected_sha256 = publication_frames()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with source.open("rb") as raw:
            initial = os.fstat(raw.fileno())
            if hashlib.file_digest(raw, "sha256").hexdigest() != expected_sha256:
                raise ValueError("The published frames SHA-256 does not match the manifest")
            raw.seek(0)
            with h5py.File(raw, "r") as dataset:
                validate_grid(dataset)
                with NamedTemporaryFile(dir=OUTPUT.parent, prefix=OUTPUT.name, suffix=".tmp", delete=False) as staged:
                    temporary = Path(staged.name)
                    with gzip.GzipFile(filename="", fileobj=staged, mode="wb", compresslevel=5, mtime=0) as bundle:
                        # Each frame stores one C-order uint16 array per field, wind before waves.
                        for index in range(FRAME_COUNT):
                            analysis_valid = dataset["analysis_valid"][index] == 1
                            for variable, validity, cap in DISPLAY_FIELDS:
                                bundle.write(encode_field(dataset[variable][index], dataset[validity][index],
                                                          analysis_valid, cap))
            final = os.fstat(raw.fileno())
            if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
                raise ValueError("The published frames changed while building the trial")
        temporary.replace(OUTPUT)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    with OUTPUT.open("rb") as result:
        digest = hashlib.file_digest(result, "sha256").hexdigest()
    print(f"{OUTPUT.relative_to(ROOT)}  {OUTPUT.stat().st_size:,} bytes  sha256={digest}")


if __name__ == "__main__":
    main()
