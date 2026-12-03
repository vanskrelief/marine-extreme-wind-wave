"""Measure fixed-scale saturation on verified history and expanded replay data."""
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.member_c.map_style import FIELDS, PALETTE
from src.member_c.vis_reader import VisData


def read_ref(ref):
    return VisData(ref["manifest_path"], ref["manifest_sha256"])


def measure(data, cid):
    fields = data.replay_fields(cid)
    times = data.map_axes(cid)["valid_time"]
    result = {}
    for label, (name, valid, unit, upper) in FIELDS.items():
        values = fields[name].values
        valid_cells = (fields[valid].values == 1) & np.isfinite(values)
        samples = values[valid_cells]
        indices = np.unravel_index(np.nanargmax(np.where(valid_cells, values, np.nan)), values.shape)
        t, y, x = indices
        clipped = int(np.count_nonzero(samples > upper))
        result[label] = {
            "unit": unit, "upper": upper, "valid_cell_times": int(samples.size),
            "over_limit_cell_times": clipped, "over_limit_fraction": clipped / samples.size,
            "over_limit_cells_at_peak_frame": int(np.count_nonzero(valid_cells[t] & (values[t] > upper))),
            "at_or_above_top_color_cell_times": int(np.count_nonzero(samples >= upper)),
            "p50_p95_p99": np.quantile(samples, [.5, .95, .99]).tolist(),
            "maximum": float(samples.max()), "frame_index": int(t), "valid_time_utc": times[t],
            "latitude": float(fields.latitude.values[y]), "longitude": float(fields.longitude.values[x]),
        }
    return {"manifest_path": data.manifest_path, "manifest_sha256": data.manifest_sha256,
            "frames": len(times), "variables": result}


def main():
    pilot_ref = json.loads((ROOT / "outputs/member_C_expanded_vis_preview_v1/preview_entry.json")
                           .read_text(encoding="utf-8"))
    measurements = {"history-MUIFA202212": measure(VisData(), "history-MUIFA202212")}
    entries = [(pilot_ref, row["context_id"]) for row in read_ref(pilot_ref).contexts()]
    live = json.loads((ROOT / "outputs/member_B_expanded_forecasts/cycles.json").read_text(encoding="utf-8"))
    entries += [(ref, f"expanded-forecast-{cycle}") for cycle, ref in live["cycles"].items()]
    for ref, cid in entries:
        measurements[cid] = measure(read_ref(ref), cid)
    print(json.dumps({"status": "passed", "scope": "all valid original 0.5-degree cell-times in the listed windows",
                      "palette_sha256": hashlib.sha256((ROOT / "assets/map/vis_style.json").read_bytes()).hexdigest(),
                      "palette": PALETTE, "windows": measurements}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
