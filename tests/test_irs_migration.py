from pathlib import Path
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

from src.cleaning.irs_migration import (
    IRS_ENHANCED_MATCHING_BREAK_FLAG,
    SOURCE_ID,
    clean_irs_soi_county_migration,
    irs_migration_lineage,
)
from src.cleaning.runner import _source_archive_paths_by_period_and_direction
from src.common.io import sha256_file
from src.validation.qa import _irs_migration_failures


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


def _pair(tmp_path, batch, date):
    records = []
    # Outflow arrives first. The later input need not be the outflow.
    for direction, amount, hour in (("inflow", 120, 3), ("outflow", 100, 2)):
        path = tmp_path / f"{batch or 'legacy'}_{direction}.csv"
        _write_migration_file(
            path, direction, returns=amount, exemptions=2 * amount, agi=3 * amount,
        )
        records.append({
            **_record(path, "2023-2024", direction),
            "data_vintage": date, "retrieved_at": f"{date}T0{hour}:00:00+00:00",
            "relative_path": path.name, "checksum_sha256": sha256_file(path),
            "irs_batch_id": batch,
        })
    return records


def _manifest(tmp_path, records):
    (tmp_path / "metadata").mkdir(exist_ok=True)
    pd.DataFrame(records).to_csv(tmp_path / "metadata/raw_file_manifest.csv", index=False)


def test_irs_archive_selection_rejects_partial_batches_and_modified_files(tmp_path):
    old = _pair(tmp_path, None, "2026-08-01")
    new = _pair(tmp_path, "second", "2026-08-02")
    _manifest(tmp_path, [*old, new[0]])
    with pytest.raises(ValueError, match="Incomplete"):
        _source_archive_paths_by_period_and_direction(tmp_path, SOURCE_ID)
    legacy = _source_archive_paths_by_period_and_direction(tmp_path, SOURCE_ID, "2026-08-01")
    assert [path.name for path, _ in legacy] == [item["source_filename"] for item in old]
    _manifest(tmp_path, [*old, *new])
    selected = _source_archive_paths_by_period_and_direction(tmp_path, SOURCE_ID)
    assert [path.name for path, _ in selected] == [item["source_filename"] for item in new]
    _manifest(tmp_path, [*old, new[0], {**new[1], "checksum_sha256": "0" * 64}])
    with pytest.raises(ValueError, match="checksum mismatch"):
        _source_archive_paths_by_period_and_direction(tmp_path, SOURCE_ID)


def test_irs_directional_identity_and_signed_net_inputs_survive_publication(tmp_path):
    records = _pair(tmp_path, "current", "2026-08-02")
    _manifest(tmp_path, records)
    selected = _source_archive_paths_by_period_and_direction(tmp_path, SOURCE_ID)
    clean_path = tmp_path / f"data/clean/{SOURCE_ID}.parquet"
    clean_irs_soi_county_migration(selected, SOURCE_ID, clean_path, tmp_path / "coverage.csv")
    fact = pd.read_parquet(clean_path)
    for role, record in (("in", records[0]), ("out", records[1]), ("net", records[0])):
        subset = fact.loc[fact.variable_id.str.contains(f"_{role}_migration_")]
        assert len(subset) == 3
        assert subset.source_vintage.eq(record["data_vintage"]).all()
        for field in ("source_filename", "retrieved_at", "checksum_sha256", "provider_last_updated"):
            assert subset[field].eq(record[field]).all()
        if role == "net":
            for item in records:
                assert subset.quality_flag.str.contains(item["source_filename"], regex=False).all()
    lineage = irs_migration_lineage(fact)
    assert len(lineage) == 6
    assert lineage.groupby("variable_id").size().eq(2).all()
    for record, sign in zip(records, (1, -1)):
        inputs = lineage.loc[lineage.migration_direction.eq(record["migration_direction"])]
        assert inputs.source_filename.eq(record["source_filename"]).all()
        assert inputs.coefficient.eq(sign).all()
        assert inputs.checksum_sha256.eq(record["checksum_sha256"]).all()
    final = tmp_path / "data/final"
    final.mkdir()
    fact.to_parquet(final / "fact_housing_observation.parquet", index=False)
    lineage.to_parquet(final / "irs_migration_lineage.parquet", index=False)
    config = SimpleNamespace(root=tmp_path, pipeline={"database_path": "test.duckdb"})
    manifest = pd.DataFrame(records)
    with duckdb.connect(str(tmp_path / "test.duckdb")) as con:
        con.execute("CREATE SCHEMA raw; CREATE SCHEMA clean; CREATE SCHEMA analytics")
        con.execute("CREATE TABLE raw.file_manifest AS SELECT * FROM manifest")
        con.execute("CREATE TABLE clean.irs_soi_county_migration AS SELECT * FROM fact")
        con.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM fact")
        con.execute("CREATE TABLE analytics.irs_migration_lineage AS SELECT * FROM lineage")
    assert _irs_migration_failures(config, fact).empty
    with duckdb.connect(str(tmp_path / "test.duckdb")) as con:
        con.execute("UPDATE raw.file_manifest SET migration_direction = 'outflow'")
    assert _irs_migration_failures(config, fact).detail.str.contains("identities").any()
    lineage.iloc[:-1].to_parquet(final / "irs_migration_lineage.parquet", index=False)
    assert _irs_migration_failures(config, fact).detail.str.contains("lineage Parquet").any()
    fact.loc[fact.variable_id.str.contains("_net_migration_"), "value"] += 1
    with pytest.raises(ValueError, match="Invalid IRS migration inputs"):
        irs_migration_lineage(fact)
