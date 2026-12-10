from pathlib import Path

import pandas as pd
import pytest

from src.cleaning.irs_migration import (
    IRS_ENHANCED_MATCHING_BREAK_FLAG,
    clean_irs_soi_county_migration,
)


def _write_migration_file(
    path: Path,
    direction: str,
    *,
    returns: int,
    exemptions: int,
    agi: int,
) -> None:
    if direction == "inflow":
        coordinates = {
            "dest_statefips": "06",
            "dest_countyfips": "037",
            "origin_statefips": "96",
            "origin_countyfips": "000",
        }
    else:
        coordinates = {
            "dest_statefips": "96",
            "dest_countyfips": "000",
            "origin_statefips": "06",
            "origin_countyfips": "037",
        }
    pd.DataFrame(
        [
            {
                **coordinates,
                "n1": returns,
                "n2": exemptions,
                "agi": agi,
            }
        ]
    ).to_csv(path, index=False)


def _record(path: Path, period: str, direction: str) -> dict[str, str]:
    return {
        "source_id": "irs_soi_county_migration",
        "archive_period": period,
        "migration_direction": direction,
        "data_vintage": period,
        "retrieved_at": "2026-08-07T00:00:00+00:00",
        "source_filename": path.name,
        "checksum_sha256": f"checksum-{period}-{direction}",
        "provider_last_updated": f"{period[-4:]}-12-31",
    }


def test_irs_2022_2023_method_break_is_flagged_without_changing_values(tmp_path):
    archive_files: list[tuple[Path, dict[str, str]]] = []
    for period, inflow, outflow in (
        ("2021-2022", (120, 240, 360), (100, 200, 300)),
        ("2022-2023", (150, 300, 450), (110, 220, 330)),
    ):
        for direction, values in (("inflow", inflow), ("outflow", outflow)):
            path = tmp_path / f"{direction}_{period}.csv"
            _write_migration_file(
                path,
                direction,
                returns=values[0],
                exemptions=values[1],
                agi=values[2],
            )
            archive_files.append((path, _record(path, period, direction)))

    result = clean_irs_soi_county_migration(
        archive_files,
        "irs_soi_county_migration",
        tmp_path / "clean.parquet",
        tmp_path / "coverage.csv",
    )

    prior = result.loc[result["observation_date"].eq("2022-12-31")]
    changed = result.loc[result["observation_date"].eq("2023-12-31")]
    assert len(prior) == len(changed) == 9
    assert ~prior["quality_flag"].str.contains(IRS_ENHANCED_MATCHING_BREAK_FLAG).any()
    assert changed["quality_flag"].str.contains(
        IRS_ENHANCED_MATCHING_BREAK_FLAG
    ).all()
    assert changed["quality_flag"].str.startswith(
        "filing_year_pair_2022-2023;"
    ).all()
    net_exemptions = changed.loc[
        changed["variable_id"].eq("irs_soi_net_migration_exemptions"),
        "value",
    ].item()
    assert net_exemptions == 80
    assert changed["reported_value"].equals(changed["value"])
    assert set(changed["transformation_id"]) == {
        "irs_soi_county_migration_net_v2"
    }
    assert not changed["is_imputed"].any()
    assert not changed["is_interpolated"].any()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "latin1"])
def test_irs_provider_encodings_preserve_inflow_outflow_and_raw_bytes(tmp_path, encoding):
    archives = []
    original_bytes = {}
    for direction, amount in (("inflow", 120), ("outflow", 100)):
        # The real inflow and outflow files place different FIPS headers first,
        # so a BOM must not corrupt either destination or origin selection.
        if direction == "inflow":
            coordinates = {"y2_statefips": "06", "y2_countyfips": "037",
                           "y1_statefips": "96", "y1_countyfips": "000"}
        else:
            coordinates = {"y1_statefips": "06", "y1_countyfips": "037",
                           "y2_statefips": "96", "y2_countyfips": "000"}
        path = tmp_path / f"{direction}.csv"
        pd.DataFrame([{**coordinates, "county_name": "Peña County",
                       "n1": amount, "n2": amount * 2, "agi": amount * 3}]).to_csv(
            path, index=False, encoding=encoding
        )
        original_bytes[path] = path.read_bytes()
        archives.append((path, _record(path, "2023-2024", direction)))

    result = clean_irs_soi_county_migration(
        archives, "irs_soi_county_migration", tmp_path / "clean.parquet",
        tmp_path / "coverage.csv",
    )
    values = result.set_index("variable_id")["value"].to_dict()
    assert len(result) == 9
    assert values["irs_soi_in_migration_returns"] == 120
    assert values["irs_soi_out_migration_returns"] == 100
    assert values["irs_soi_net_migration_returns"] == 20
    assert values["irs_soi_net_migration_exemptions"] == 40
    assert values["irs_soi_net_migration_agi"] == 60
    assert set(result["geo_id"]) == {"COUNTY_06037"}
    assert set(result["county_fips"]) == {"06037"}
    assert set(result["observation_date"]) == {pd.Timestamp("2024-12-31")}
    assert set(result["transformation_id"]) == {"irs_soi_county_migration_net_v2"}
    for path, content in original_bytes.items():
        assert path.read_bytes() == content


def test_irs_bom_does_not_hide_a_missing_required_column(tmp_path):
    path = tmp_path / "missing_exemptions.csv"
    pd.DataFrame([{"y2_statefips": "06", "y2_countyfips": "037",
                   "y1_statefips": "96", "y1_countyfips": "000",
                   "n1": 120, "agi": 360}]).to_csv(path, index=False, encoding="utf-8-sig")
    with pytest.raises(ValueError, match=r"schema change.*\['n2'\]"):
        clean_irs_soi_county_migration(
            [(path, _record(path, "2023-2024", "inflow"))],
            "irs_soi_county_migration", tmp_path / "clean.parquet",
            tmp_path / "coverage.csv",
        )
