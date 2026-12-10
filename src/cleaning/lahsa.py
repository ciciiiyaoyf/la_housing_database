"""Read LAHSA's complete 2026 LA CoC PIT summary into existing PIT variables.

The annual index is December 31, not the count night. The provider identifies
January 2026 but no precise night in this summary, so retain that month as the
source period and leave source_observation_date unknown. Raw tract tallies are
not a substitute for this complete counted/estimated population summary.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd
from pypdf import PdfReader

from src.cleaning.common import finalize, metadata_fields
from src.common.io import sha256_file

SOURCE_ID = "lahsa_pit_coc_2026"
PROVIDER = "Los Angeles Homeless Services Authority"
TRANSFORMATION_ID = "lahsa_pit_native_coc_v1"
VARIABLES = {
    "total": "hud_pit_overall_homeless_annual",
    "sheltered": "hud_pit_sheltered_homeless_annual",
    "unsheltered": "hud_pit_unsheltered_homeless_annual",
}
_INTEGER = r"(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)"


@dataclass(frozen=True)
class LahsaPITSummary:
    year: int
    total: int
    sheltered: int
    unsheltered: int
    data_as_of: str
    pdf_created: str


def _unique_date(text: str, label: str) -> str:
    matches = re.findall(rf"{re.escape(label)}\s+(\d{{1,2}}/\d{{1,2}}/\d{{4}})\b", text)
    if not matches or len(set(matches)) != 1:
        raise ValueError(f"LAHSA summary has missing or ambiguous {label} dates")
    try:
        return datetime.strptime(matches[0], "%m/%d/%Y").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"LAHSA summary has invalid {label} date") from exc


def parse_lahsa_text(text: str) -> LahsaPITSummary:
    """Fail closed on a different population, layout, year, or inconsistent totals."""
    normalized = " ".join(text.split())
    titles = re.findall(r"(20\d{2}) Greater Los Angeles Homeless Count", normalized)
    if not titles or set(titles) != {"2026"}:
        raise ValueError("LAHSA summary must identify the 2026 Homeless Count")
    if "2026 Greater Los Angeles Homeless Count Los Angeles Continuum of Care" not in normalized:
        raise ValueError("LAHSA summary does not identify native Los Angeles CoC geography")
    scope = (
        "The Los Angeles Continuum of Care covers all of LA County except "
        "Pasadena, Glendale, and Long Beach."
    )
    if scope not in normalized:
        raise ValueError("LAHSA summary has missing or changed native CoC exclusions")
    count_years = re.findall(r"single night in Jan(?:uary)? (20\d{2})\.", normalized)
    if not count_years or set(count_years) != {"2026"}:
        raise ValueError("LAHSA summary must identify a January 2026 PIT observation")
    if "Population Total Sheltered Unsheltered" not in normalized:
        raise ValueError("LAHSA summary has unexpected population column order")
    rows = re.findall(r"(?m)^\s*All Persons\b[^\r\n]*", text)
    if len(rows) != 1:
        raise ValueError("LAHSA summary must contain exactly one All Persons row")
    match = re.fullmatch(
        rf"\s*All Persons\s+({_INTEGER})\s+({_INTEGER})\s+({_INTEGER})"
        rf"\s+±\s*{_INTEGER}\s+(?:VP|MP|MI|VI)\s+100%\s*",
        rows[0],
    )
    if match is None:
        raise ValueError("LAHSA All Persons row has malformed or noninteger counts")
    total, sheltered, unsheltered = (int(value.replace(",", "")) for value in match.groups())
    if total != sheltered + unsheltered:
        raise ValueError("LAHSA All Persons total does not equal sheltered plus unsheltered")
    data_as_of = _unique_date(text, "Data as of")
    pdf_created = _unique_date(text, "PDF created")
    if not ("2026-01-31" <= data_as_of <= pdf_created <= "2026-12-31"):
        raise ValueError("LAHSA source dates are inconsistent with the 2026 PIT year")
    return LahsaPITSummary(2026, total, sheltered, unsheltered, data_as_of, pdf_created)


def extract_pdf_text(payload: bytes) -> str:
    """Extract provider text without rewriting or converting the archived PDF."""
    reader = PdfReader(io.BytesIO(payload))
    if reader.is_encrypted:
        raise ValueError("LAHSA summary is unexpectedly encrypted")
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def read_lahsa_summary(payload: bytes) -> LahsaPITSummary:
    if not payload.startswith(b"%PDF-"):
        raise ValueError("LAHSA response is not a PDF; HTTP success alone is insufficient")
    return parse_lahsa_text(extract_pdf_text(payload))


def clean_lahsa(path: Path, record: dict[str, str], output_path: Path) -> pd.DataFrame:
    """Emit three existing annual PIT IDs at COC_CA-600 only, with provenance."""
    if record.get("source_id") != SOURCE_ID:
        raise ValueError("LAHSA cleaner requires its configured full-CoC source ID")
    if not record.get("checksum_sha256") or sha256_file(path) != record["checksum_sha256"]:
        raise ValueError("LAHSA raw file checksum differs from the manifest")
    summary = read_lahsa_summary(path.read_bytes())
    if record.get("data_vintage") != summary.pdf_created:
        raise ValueError("LAHSA manifest vintage differs from the PDF creation date")
    for field, expected in (
        ("provider_last_updated", summary.pdf_created),
        ("source_data_as_of", summary.data_as_of),
    ):
        if record.get(field) and record[field] != expected:
            raise ValueError(f"LAHSA manifest {field} differs from the provider PDF")
    base_metadata = metadata_fields(record)
    rows = []
    for field, variable_id in VARIABLES.items():
        measurement = "provider_sheltered_count" if field == "sheltered" else "provider_pit_estimate"
        rows.append({
            "observation_date": f"{summary.year}-12-31",
            "source_observation_date": None,
            "period_start": f"{summary.year}-01-01",
            "period_end": f"{summary.year}-01-31",
            "geo_id": "COC_CA-600", "state_fips": "06", "county_fips": None,
            "variable_id": variable_id, "value": getattr(summary, field),
            "reported_value": getattr(summary, field), "unit": "people",
            "provider": PROVIDER, "native_frequency": "annual_point_in_time",
            "final_frequency": "annual", **base_metadata,
            "transformation_id": TRANSFORMATION_ID,
            "is_imputed": False, "is_interpolated": False,
            "is_seasonally_adjusted": False,
            "quality_flag": (
                f"observed_native_coc;full_pit;not_county;{measurement};"
                "count_month=2026-01;exact_count_night_unavailable;"
                "dec31_is_annual_index;"
                f"source_data_as_of={summary.data_as_of}"
            ),
        })
    return finalize(pd.DataFrame(rows), output_path)
