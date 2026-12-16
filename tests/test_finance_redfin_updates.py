"""Statewide finance indicators from the current Redfin county bundle."""
import hashlib
import json
import zipfile

import pandas as pd
import pytest

from src.cleaning.redfin_county import PUBLIC_BASE, SCHEMA_VERSION
from src.housing_finance_monthly.sources import (
    CALIFORNIA_COUNTY_NAME_TO_FIPS, read_all_ca_redfin_monthly,
)


@pytest.fixture
def rows():
    return pd.DataFrame({
        "REGION NAME": [f"{county}, CA" for county in CALIFORNIA_COUNTY_NAME_TO_FIPS],
        "FREQUENCY": "Monthly", "REGION TYPE": "County", "IS SEASONALLY ADJUSTED": "false",
        "LAST UPDATED": "2026-12-03", "PERIOD BEGIN": "2026-11-01", "PERIOD END": "2026-11-30",
        "HOMES SOLD": "17", "MEDIAN SALE PRICE NSA ($)": "400000",
    })


def _bundle(tmp_path, rows, *, corrupt=False):
    index = {key: {"monthly": {"county": {"all": f"{key}/monthly/all_counties.csv"}}}
             for key in ("housing_market", "price_drops")}
    files = {
        "index.json": json.dumps(index).encode(),
        "housing_market.csv": rows.to_csv(index=False).encode(),
        "price_drops.csv": b"unused\n",
    }
    manifest = {"schema_version": SCHEMA_VERSION, "source_id": "redfin_county_monthly", "members": {}}
    path = tmp_path / "redfin_county_monthly.zip"
    with zipfile.ZipFile(path, "x") as archive:
        for name, contents in files.items():
            relative = name if name == "index.json" else index[name[:-4]]["monthly"]["county"]["all"]
            manifest["members"][name] = {
                "checksum_sha256": hashlib.sha256(contents).hexdigest(),
                "source_filename": relative.split("/")[-1],
                "download_url": PUBLIC_BASE + relative,
                "retrieved_at": "2026-12-08T00:00:00Z",
            }
            if corrupt and name == "housing_market.csv":
                contents += b"changed"
            archive.writestr(name, contents)
        archive.writestr("manifest.json", json.dumps(manifest))
    return path


def test_finance_redfin_bundle_keeps_all_counties_nsa_missingness_and_identity(tmp_path, rows):
    rows.loc[0, "HOMES SOLD"] = "NA"
    adjusted = rows.iloc[:1].copy()
    adjusted["IS SEASONALLY ADJUSTED"] = "true"
    adjusted["HOMES SOLD"] = "27"
    other = rows.iloc[:1].copy()
    other["REGION NAME"] = "Orange County, NY"
    path = _bundle(tmp_path, pd.concat([rows, adjusted, other]))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    actual = read_all_ca_redfin_monthly(
        path, chunksize=13,
        source_metadata={"source_vintage": "2026-12-03", "retrieved_at": "2026-12-08T00:00:00Z"},
    )
    assert len(actual) == 58
    assert set(actual.county_fips) == set(CALIFORNIA_COUNTY_NAME_TO_FIPS.values())
    assert actual.month.eq(pd.Timestamp("2026-11-30")).all()
    assert not actual.is_seasonally_adjusted.any()
    assert actual.loc[actual.county_fips.eq("06001"), "purchase_value_proxy"].isna().all()
    assert actual.loc[actual.county_fips.ne("06001"), "purchase_value_proxy"].eq(6_800_000).all()
    assert actual.source_filename.eq(path.name).all()
    assert actual.source_vintage.eq("2026-12-03").all()
    assert actual.retrieved_at.eq("2026-12-08T00:00:00Z").all()
    assert actual.checksum_sha256.eq(digest).all()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("kind, message", [
    ("incomplete", "all 58"),
    ("duplicate", "Duplicate NSA"),
    ("bad_checksum", "checksum mismatch"),
    ("bad_date", "calendar month"),
    ("adjustment", "seasonal adjustment"),
    ("malformed_count", "numeric"),
])
def test_finance_bundle_rejects_invalid_inputs(tmp_path, rows, kind, message):
    if kind == "incomplete":
        rows = rows.iloc[:8]
    elif kind == "duplicate":
        rows = pd.concat([rows, rows.iloc[:1]])
    elif kind == "bad_date":
        rows.loc[1, "PERIOD BEGIN"] = "2026-09-01"
    elif kind == "adjustment":
        rows.loc[1, "IS SEASONALLY ADJUSTED"] = "unknown"
    elif kind == "malformed_count":
        rows.loc[1, "HOMES SOLD"] = "unknown"
    path = _bundle(tmp_path, rows, corrupt=kind == "bad_checksum")
    with pytest.raises(ValueError, match=message):
        read_all_ca_redfin_monthly(path)
