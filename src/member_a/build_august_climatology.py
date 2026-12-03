"""Build the 2001-2020 August ERA5 same-month baseline after 20-year QC."""

from .build_august_climatology_generic import build


if __name__ == "__main__":
    build(8)
