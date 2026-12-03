"""Fetch missing official JMA annual position tables for frozen candidates."""

from __future__ import annotations

from pathlib import Path
from urllib.request import Request, urlopen

from .prepare_candidate_cases import read_jma_annual_csv
from .trial_download_climatology import ROOT, save_json, sha256, utc_now


TRACKS = {2021: "2106", 2023: "2305"}
BASE = ROOT / "data/raw/track/jma"


def main() -> None:
    for year, storm_number in TRACKS.items():
        url = f"https://www.data.jma.go.jp/typhoon/position_table/table{year}.csv"
        target = BASE / f"table{year}.csv"
        if not target.is_file():
            stage = target.with_suffix(".csv.part")
            if stage.exists():
                raise FileExistsError(f"Inspect partial source before retry: {stage}")
            with urlopen(Request(url, headers={"User-Agent": "ExtremeWindWaveResearch/1.0"}), timeout=60) as response:
                body = response.read()
            if not body:
                raise ValueError(f"Empty JMA CSV: {url}")
            stage.write_bytes(body)
            try:
                read_jma_annual_csv(stage, storm_number, year)
            except Exception:
                stage.unlink()
                raise
            stage.replace(target)
        points = read_jma_annual_csv(target, storm_number, year)
        metadata = {"source_url": url, "year": year, "candidate_jma_number": storm_number,
                    "source_status": "JMA final position table CSV", "retrieved_or_verified_utc": utc_now(),
                    "path": target.relative_to(ROOT).as_posix(), "bytes": target.stat().st_size,
                    "sha256": sha256(target), "candidate_points": len(points)}
        save_json(BASE / f"table{year}_source.json", metadata)
        print(f"JMA {year} / {storm_number}: {len(points)} points verified", flush=True)


if __name__ == "__main__":
    main()
