"""Shared Turbo display scales for wind speed and significant wave height."""
import json
from pathlib import Path

PALETTE = json.loads((Path(__file__).resolve().parents[2] / "assets/map/vis_style.json").read_text(encoding="utf-8"))
FIELDS = {label: (row["variable"], row["valid"], row["unit"], row["stops"][-1][0])
          for label, row in PALETTE.items()}
PEAK_COLORS = {"wind_peak": PALETTE["风速"]["curve"], "wave_peak": PALETTE["有效波高"]["curve"]}


def matplotlib_field_style(field):
    """Return mesh and colorbar options for a physical field."""
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    from matplotlib.ticker import FixedFormatter

    scale = PALETTE[field]
    stops = scale["stops"]
    maximum = stops[-1][0]
    # Align the lookup table with the 25 shared Turbo stops.
    colors = LinearSegmentedColormap.from_list(
        "turbo", [(value / maximum, color) for value, color in stops], N=2401,
    ).with_extremes(bad="#dddddd")
    ticks = scale["ticks"]
    labels = [f"{tick:g}" for tick in ticks[:-1]] + [f"{maximum:g}+"]
    return (
        {"cmap": colors, "norm": Normalize(vmin=0, vmax=maximum, clip=True)},
        {"ticks": ticks, "format": FixedFormatter(labels)},
    )
