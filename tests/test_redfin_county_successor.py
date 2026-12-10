import hashlib
import json
import zipfile
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

from src.cleaning.redfin_county import (
    MEMBER_METRICS, SCHEMA_VERSION, clean_redfin_county_bundle,
    validate_county_bundle, load_accepted_redfin_county_history,
)
from src.geography.comparable_counties import COMPARABLE_COUNTIES


def _frames():
    result = {}
    for member, metrics in MEMBER_METRICS.items():
        rows = []
        for fips, name in COMPARABLE_COUNTIES:
            for end in ["2026-10-31", "2026-11-30"]:
                row = {
                    "LAST UPDATED": "2026-12-03", "FREQUENCY": "Monthly",
                    "PERIOD BEGIN": end[:7]+"-01", "PERIOD END": end,
                    "REGION TYPE": "County", "REGION NAME": name+", CA",
                    "IS SEASONALLY ADJUSTED": "false",
                }
                for field, variable, _, divisor in metrics:
                    row[field] = "101.25" if variable == "sale_to_list_ratio" else "17.01" if divisor == 100 else "100"
                if member == "housing_market.csv":
                    row["ACTIVE LISTINGS"] = "999"
                rows.append(row)
        result[member] = pd.DataFrame(rows)
    return result


def _bundle(tmp_path, frames=None, *, manifest_edit=None, extra_member=None,
            raw_edit=None):
    frames = _frames() if frames is None else frames
    payloads = {name: frame.to_csv(index=False).encode() for name, frame in frames.items()}
    index = {product:{"monthly":{"county":{"all":product+"/monthly/all_counties.csv"}}}
             for product in ["housing_market","price_drops"]}
    payloads["index.json"] = json.dumps(index).encode()
    urls = {"index.json":"index.json","housing_market.csv":"housing_market/monthly/all_counties.csv",
            "price_drops.csv":"price_drops/monthly/all_counties.csv"}
    manifest = {"schema_version": SCHEMA_VERSION, "members": {
        name: {"checksum_sha256": hashlib.sha256(body).hexdigest(),
               "source_filename": "index.json" if name=="index.json" else "all_counties.csv",
               "download_url": "https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/"+urls[name],
               "retrieved_at": "2026-12-09T15:00:00+00:00"}
        for name, body in payloads.items()}}
    if manifest_edit: manifest_edit(manifest)
    if raw_edit: raw_edit(payloads)
    path = tmp_path/"county_bundle.zip"
    with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in payloads.items(): archive.writestr(name,body)
        archive.writestr("manifest.json",json.dumps(manifest))
        if extra_member: archive.writestr(extra_member,b"unreviewed")
    record = {"source_id":"redfin_county_monthly","data_vintage":"2026-12-03",
              "retrieved_at":"2026-12-09T15:01:00+00:00","source_filename":path.name,
              "checksum_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
              "provider_last_updated":"2026-12-03"}
    return path,record


def test_successor_preserves_units_inventory_and_manifest_lineage(tmp_path):
    path, record = _bundle(tmp_path)
    source = validate_county_bundle(path)
    assert source["source_first_observation"] == "2026-10-31"
    assert source["source_latest_observation"] == "2026-11-30"
    assert source["row_count"] == 8*2*9
    clean = clean_redfin_county_bundle(path,record,tmp_path/"clean.parquet")
    assert len(clean) == 144
    assert set(clean.county_fips) == {x[0] for x in COMPARABLE_COUNTIES}
    assert clean.checksum_sha256.eq(record["checksum_sha256"]).all()
    assert clean.source_filename.eq(path.name).all()
    assert not clean.is_seasonally_adjusted.any()
    assert not clean.is_imputed.any() and not clean.is_interpolated.any()
    assert clean.loc[clean.variable_id.eq("active_inventory"),"value"].eq(100).all()
    assert clean.loc[clean.variable_id.eq("sale_to_list_ratio"),"value"].eq(1.0125).all()
    drops = clean[clean.variable_id.eq("price_drop_share")]
    assert drops.value.to_list() == pytest.approx([.1701]*len(drops))
    assert drops.reported_value.eq(17.01).all()
    assert len(pd.read_parquet(tmp_path/"clean.parquet")) == 144


def test_successor_keeps_provider_nulls_and_ignores_sa_rows(tmp_path):
    frames = _frames()
    market = frames["housing_market.csv"]
    market.loc[0,"HOMES SOLD"] = "NA"
    adjusted = market.copy()
    adjusted["IS SEASONALLY ADJUSTED"] = "true"
    adjusted["HOMES SOLD"] = "9999"
    frames["housing_market.csv"] = pd.concat([market,adjusted],ignore_index=True)
    path,record = _bundle(tmp_path,frames)
    clean = clean_redfin_county_bundle(path,record,tmp_path/"clean.parquet")
    sold = clean[clean.variable_id.eq("homes_sold")]
    assert sold.value.isna().sum() == 1
    assert sold.value.max() == 100
    assert len(sold) == 16


@pytest.mark.parametrize("token", ["oops", "inf", "-inf", "nan"])
def test_invalid_numeric_tokens_stop_validation(tmp_path,token):
    frames = _frames();frames["housing_market.csv"].loc[0,"INVENTORY"] = token
    path,_ = _bundle(tmp_path,frames)
    with pytest.raises(ValueError,match="numeric"):
        validate_county_bundle(path)


@pytest.mark.parametrize("column,value,message", [
    ("IS SEASONALLY ADJUSTED","","seasonal"),
    ("IS SEASONALLY ADJUSTED","unknown","seasonal"),
    ("FREQUENCY","Rolling 3 Months","frequency"),
    ("REGION TYPE","Zip","geography"),
    ("PERIOD BEGIN","2026-09-01","calendar"),
    ("PERIOD END","2026-10-30","calendar"),
    ("LAST UPDATED","2026-09-01","after LAST UPDATED"),
    ("LAST UPDATED","2026-12-04","consistent LAST UPDATED"),
])
def test_metadata_and_calendar_violations_stop(tmp_path,column,value,message):
    frames=_frames();frames["housing_market.csv"].loc[0,column]=value
    path,_=_bundle(tmp_path,frames)
    with pytest.raises(ValueError,match=message): validate_county_bundle(path)


def test_missing_seasonal_flag_is_not_inferred_from_header(tmp_path):
    frames=_frames();frames["housing_market.csv"]=frames["housing_market.csv"].drop(columns="IS SEASONALLY ADJUSTED")
    path,_=_bundle(tmp_path,frames)
    with pytest.raises(ValueError,match="Missing county source columns"):
        validate_county_bundle(path)


def test_duplicate_nsa_keys_stop(tmp_path):
    frames=_frames();frames["housing_market.csv"]=pd.concat([frames["housing_market.csv"],frames["housing_market.csv"].iloc[[0]]])
    path,_=_bundle(tmp_path,frames)
    with pytest.raises(ValueError,match="Duplicate NSA"):validate_county_bundle(path)


def test_wrong_state_cannot_supply_missing_california_county(tmp_path):
    frames=_frames()
    for member in frames:
        mask=frames[member]["REGION NAME"].eq("Orange County, CA")
        frames[member].loc[mask,"REGION NAME"]="Orange County, NY"
    path,_=_bundle(tmp_path,frames)
    with pytest.raises(ValueError,match="all eight"):validate_county_bundle(path)


def test_member_rows_are_not_truncated_to_an_intersection(tmp_path):
    frames=_frames();frames["price_drops.csv"]=frames["price_drops.csv"].iloc[1:]
    path,record=_bundle(tmp_path,frames)
    clean=clean_redfin_county_bundle(path,record,tmp_path/"clean.parquet")
    assert len(clean)==143
    assert len(clean[clean.variable_id.eq("homes_sold")])==16
    assert len(clean[clean.variable_id.eq("price_drop_share")])==15


def test_provider_members_can_have_independent_releases_and_endpoints(tmp_path):
    frames=_frames()
    drops=frames["price_drops.csv"]
    drops=drops[drops["PERIOD END"].eq("2026-10-31")].copy()
    drops["LAST UPDATED"]="2026-11-03"
    frames["price_drops.csv"]=drops
    path,record=_bundle(tmp_path,frames)
    meta=validate_county_bundle(path)
    assert meta["source_latest_observation"]=="2026-11-30"
    assert meta["member_coverage"]["price_drops.csv"]["source_latest_observation"]=="2026-10-31"
    clean=clean_redfin_county_bundle(path,record,tmp_path/"clean.parquet")
    market=clean[~clean.variable_id.eq("price_drop_share")]
    drops=clean[clean.variable_id.eq("price_drop_share")]
    assert market.provider_last_updated.eq("2026-12-03").all()
    assert drops.provider_last_updated.eq("2026-11-03").all()
    assert drops.observation_date.max()==pd.Timestamp("2026-10-31")


def test_member_checksum_prevents_silent_source_change(tmp_path):
    path,_=_bundle(tmp_path,raw_edit=lambda p:p.update({"index.json":b'{"changed":true}'}))
    with pytest.raises(ValueError,match="checksum mismatch"):validate_county_bundle(path)


def test_exact_bundle_member_set_and_schema_required(tmp_path):
    path,_=_bundle(tmp_path,extra_member="../../external.csv")
    with pytest.raises(ValueError,match="exactly four"):validate_county_bundle(path)
    path,_=_bundle(tmp_path,manifest_edit=lambda m:m.update(schema_version="unknown"))
    with pytest.raises(ValueError,match="schema_version"):validate_county_bundle(path)


def test_cleaning_rejects_misbound_raw_record(tmp_path):
    path,record=_bundle(tmp_path)
    record["checksum_sha256"]="0"*64
    with pytest.raises(ValueError,match="file-manifest record"):
        clean_redfin_county_bundle(path,record,tmp_path/"clean.parquet")
    assert not (tmp_path/"clean.parquet").exists()


def test_manifest_urls_must_match_archived_published_index(tmp_path):
    path,_=_bundle(tmp_path,manifest_edit=lambda m:m["members"]["housing_market.csv"].update(
        download_url="https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/housing_market/monthly/unpublished.csv"))
    with pytest.raises(ValueError,match="differs from archived provider index"):
        validate_county_bundle(path)


def test_manifest_preserves_published_original_basename(tmp_path):
    path,_=_bundle(tmp_path,manifest_edit=lambda m:m["members"]["price_drops.csv"].update(source_filename="renamed.csv"))
    with pytest.raises(ValueError,match="published basename"):
        validate_county_bundle(path)


def test_successor_output_replaces_history_instead_of_appending(tmp_path):
    path,record=_bundle(tmp_path)
    output=tmp_path/"clean.parquet"
    pd.DataFrame({"obsolete_legacy_row":[1]}).to_parquet(output)
    result=clean_redfin_county_bundle(path,record,output)
    assert "obsolete_legacy_row" not in result
    assert len(result)==144


def _later_frames():
    frames = _frames()
    for member, frame in frames.items():
        later = frame[frame["PERIOD END"].eq("2026-11-30")].copy()
        later["PERIOD BEGIN"] = "2026-12-01"
        later["PERIOD END"] = "2026-12-31"
        frames[member] = pd.concat([frame, later], ignore_index=True)
        frames[member]["LAST UPDATED"] = "2027-01-03"
    return frames


@pytest.mark.parametrize("loss", ["initial_month", "newly_missing_value"])
def test_successor_cannot_lose_accepted_observations_when_total_coverage_grows(tmp_path, loss):
    path, record = _bundle(tmp_path)
    output = tmp_path/"clean.parquet"
    accepted = clean_redfin_county_bundle(path, record, output)
    original_output = output.read_bytes()
    frames = _later_frames()
    market = frames["housing_market.csv"]
    if loss == "initial_month":
        frames["housing_market.csv"] = market.drop(index=0)
    else:
        market.loc[0, "HOMES SOLD"] = "NA"
    path, record = _bundle(tmp_path, frames)
    record.update(provider_last_updated="2027-01-03", data_vintage="2027-01-03")
    assert validate_county_bundle(path)["row_count"] > len(accepted)
    with pytest.raises(ValueError, match="loses .* accepted nonmissing observations") as failure:
        clean_redfin_county_bundle(path, record, output, accepted_history=accepted)
    assert "COUNTY_06037" in str(failure.value)
    assert "2026-10-31" in str(failure.value)
    assert output.read_bytes() == original_output


def test_successor_allows_revisions_additions_and_retained_provider_nulls(tmp_path):
    initial = _frames()
    initial["housing_market.csv"].loc[1, "INVENTORY"] = "NA"
    path, record = _bundle(tmp_path, initial)
    accepted = clean_redfin_county_bundle(path, record, tmp_path/"accepted.parquet")
    frames = _later_frames()
    frames["housing_market.csv"].loc[0, "HOMES SOLD"] = "123"
    frames["housing_market.csv"].loc[1, "INVENTORY"] = "NA"
    path, record = _bundle(tmp_path, frames)
    record.update(provider_last_updated="2027-01-03", data_vintage="2027-01-03")
    result = clean_redfin_county_bundle(
        path, record, tmp_path/"replacement.parquet", accepted_history=accepted,
    )
    revised = result[
        result.geo_id.eq("COUNTY_06037") & result.variable_id.eq("homes_sold")
        & result.observation_date.eq("2026-10-31")
    ]
    assert revised.value.tolist() == [123]
    assert len(result) == 216
    assert result.value.isna().sum() == 1
    assert result.source_vintage.eq("2027-01-03").all()


def _history_config(tmp_path):
    return SimpleNamespace(root=tmp_path, pipeline={"database_path": "live.duckdb"})


def test_history_loader_reads_only_actual_county_source_from_duckdb(tmp_path):
    config = _history_config(tmp_path)
    with duckdb.connect(str(tmp_path/"live.duckdb")) as connection:
        connection.execute("CREATE SCHEMA analytics")
        connection.execute(
            "CREATE TABLE analytics.fact_housing_observation "
            "(geo_id VARCHAR, variable_id VARCHAR, observation_date DATE, value DOUBLE, source_id VARCHAR)"
        )
        connection.executemany(
            "INSERT INTO analytics.fact_housing_observation VALUES (?, ?, ?, ?, ?)",
            [("COUNTY_06037", "homes_sold", "2026-10-31", 123, "redfin_county_monthly"),
             ("COUNTY_06037", "homes_sold", "2026-11-30", None, "redfin_county_monthly"),
             ("ZIP_90001", "homes_sold", "2026-10-31", 456, "redfin_zip_monthly"),
             ("COUNTY_06037", "zhvi", "2026-10-31", 999, "zillow_county_zhvi")],
        )
    history = load_accepted_redfin_county_history(config)
    assert list(history.columns) == ["geo_id", "variable_id", "observation_date", "value"]
    assert len(history) == 2
    assert history.geo_id.eq("COUNTY_06037").all()
    assert history.variable_id.eq("homes_sold").all()
    assert history.value.iloc[0] == 123
    assert pd.isna(history.value.iloc[1])


def test_history_loader_allows_fresh_provisioning_without_creating_database(tmp_path):
    config = _history_config(tmp_path)
    assert load_accepted_redfin_county_history(config) is None
    assert not (tmp_path/"live.duckdb").exists()
    with duckdb.connect(str(tmp_path/"live.duckdb")):
        pass
    assert load_accepted_redfin_county_history(config) is None


def test_history_loader_does_not_hide_existing_database_errors(tmp_path):
    (tmp_path/"live.duckdb").write_bytes(b"not a DuckDB database")
    with pytest.raises(duckdb.Error):
        load_accepted_redfin_county_history(_history_config(tmp_path))
