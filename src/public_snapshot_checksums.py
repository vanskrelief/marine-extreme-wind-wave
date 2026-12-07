"""Verify privacy-redacted historical files declared by the public data release."""

from functools import cache
import json
from pathlib import Path
import re


_RECEIPT = Path("config/public_snapshot_checksums.json")
_CASE = r"[A-Z][A-Z0-9]*"
_RUN = r"b-[0-9a-f]{24}/manifest\.json"
_RELEASE_ID = r"[0-9a-f]{64}"
_RECEIPT_PATH = re.compile(
    rf"outputs/(?:member_B_stage2_v2/runs/{_CASE}/climatology_p95/"
    rf"|member_B_stage2/{_CASE}/(?:climatology_p95|experimental_absolute)/"
    rf"|member_B_runs/){_RUN}"
    rf"|outputs/member_B_p4_02_work/(?:spatial_controlled/executions/{_RELEASE_ID}/{_CASE}/[BC]"
    rf"|time_extensions/(?:revisions/[0-9a-f]{{20}}/)?{_CASE}/[0-9a-f]{{16}})/runs/{_RUN}"
    rf"|outputs/member_D_p4_02/(?:targeted_review/releases/{_RELEASE_ID}/data\.(?:js|json)"
    rf"|boundary_revisions/releases/{_RELEASE_ID}/review_items\.json"
    rf"|spatial_boundary/releases/{_RELEASE_ID}/(?:reference_context|review_items)\.json)"
)
_SHA256 = re.compile(r"[0-9a-f]{64}")


def supports_frozen_snapshot_path(name: str) -> bool:
    """Identify historical file families permitted in the checksum receipt."""
    return _RECEIPT_PATH.fullmatch(name) is not None


@cache
def _receipt(root: Path) -> dict[str, tuple[str, str]]:
    path = root / _RECEIPT
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Unexpected link for the public snapshot checksum receipt")
    if not path.exists():
        return {}
    if not path.is_file():
        raise ValueError("The public snapshot checksum receipt is not a file")

    entries = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("The public snapshot checksum receipt must be a JSON array")
    aliases = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "original_sha256", "public_sha256"}:
            raise ValueError("Invalid public snapshot checksum receipt entry")
        name, original, public = (entry[key] for key in ("path", "original_sha256", "public_sha256"))
        if (
            not all(isinstance(value, str) for value in (name, original, public))
            or not supports_frozen_snapshot_path(name)
            or not _SHA256.fullmatch(original)
            or not _SHA256.fullmatch(public)
            or original == public
            or name in aliases
        ):
            raise ValueError("Invalid or duplicate public snapshot checksum")
        aliases[name] = (original, public)
    return aliases


def matches_frozen_manifest_sha256(
    path: Path, expected_sha256: str, actual_sha256: str, *, root: Path
) -> bool:
    """Compare real bytes with the frozen digest or its checked-in public counterpart."""
    if actual_sha256 == expected_sha256:
        return True

    root = Path(root).resolve()
    path = Path(path).resolve()
    if not path.is_relative_to(root):
        return False
    name = path.relative_to(root).as_posix()
    if not supports_frozen_snapshot_path(name):
        return False
    return _receipt(root).get(name) == (expected_sha256, actual_sha256)
