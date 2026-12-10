"""FHFA state header compatibility must preserve the observation contract."""

from pathlib import Path

import pandas as pd
import pytest

from src.cleaning.fhfa import clean_fhfa


def _source() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "state": ["AK", "CA", "CA"],
            "yr": [2026, 2026, 2026],
            "qtr": [3, 2, 3],
            "index_nsa": [150.0, 423.49, 421.70],
            "index_sa": [151.0, 417.94, 419.97],
            "Warning": ["provider caution", "", ""],
        }
    )


def _clean(frame: pd.DataFrame, tmp_path: Path, name: str) -> pd.DataFrame:
    raw = tmp_path / f"{name}.txt"
    frame.to_csv(raw, sep="\t", index=False)
    record = {
        "source_id": "fhfa_hpi_state_purchase_only",
        "data_vintage": "2026-12-09",
        "retrieved_at": "2026-12-10T05:14:49+00:00",
        "source_filename": "official_state_file.txt",
        "checksum_sha256": "a" * 64,
    }
    return clean_fhfa(
        raw, record, "fhfa_hpi_state_purchase_only", tmp_path / f"{name}.parquet"
    )


def test_state_published_index_header_aliases_preserve_observations(tmp_path: Path):
    canonical = _source()
    alternate = canonical.rename(
        columns={"index_nsa": "indx_nsa", "index_sa": "indx_sa", "Warning": "warning"}
    )
    old = _clean(canonical, tmp_path, "old_header")
    new = _clean(alternate, tmp_path, "new_header")
    pd.testing.assert_frame_equal(old, new)

    assert len(new) == 4
    assert new["geo_id"].eq("STATE_06").all()
    assert new["state_fips"].eq("06").all()
    assert new["final_frequency"].eq("quarterly").all()
    assert new["native_frequency"].eq("quarterly").all()
    assert new["transformation_id"].eq("fhfa_purchase_only_quarterly_v1").all()
    assert not new["is_imputed"].any()
    assert not new["is_interpolated"].any()
    latest = new.loc[new["observation_date"].eq(pd.Timestamp("2026-09-30"))]
    values = latest.set_index("variable_id")
    assert values.loc["fhfa_hpi_ca_purchase_only_nsa", "value"] == pytest.approx(421.70)
    assert values.loc["fhfa_hpi_ca_purchase_only_sa", "value"] == pytest.approx(419.97)
    assert not values.loc["fhfa_hpi_ca_purchase_only_nsa", "is_seasonally_adjusted"]
    assert values.loc["fhfa_hpi_ca_purchase_only_sa", "is_seasonally_adjusted"]
    assert latest["period_start"].eq(pd.Timestamp("2026-07-01")).all()
    assert latest["period_end"].eq(pd.Timestamp("2026-09-30")).all()


@pytest.mark.parametrize("canonical,alias", [("index_nsa", "indx_nsa"), ("index_sa", "indx_sa")])
def test_state_rejects_ambiguous_index_columns(tmp_path: Path, canonical: str, alias: str):
    source = _source()
    # Even equal duplicate representations need an explicit provider contract.
    source[alias] = source[canonical]
    with pytest.raises(ValueError, match="ambiguous index columns"):
        _clean(source, tmp_path, "ambiguous")
    assert not (tmp_path / "ambiguous.parquet").exists()


@pytest.mark.parametrize("missing", ["state", "yr", "qtr", "index_nsa", "index_sa"])
def test_state_rejects_missing_required_columns(tmp_path: Path, missing: str):
    with pytest.raises(ValueError, match=f"missing required columns: {missing}"):
        _clean(_source().drop(columns=[missing]), tmp_path, "missing")
    assert not (tmp_path / "missing.parquet").exists()
