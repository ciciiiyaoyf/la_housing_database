"""Read-only evidence for model training periods, source vintages and refresh dates.

``build(root, out)`` writes four CSVs plus a manifest; it never fits a model,
changes DuckDB, reads archived raw data or treats a calendar as ingestion proof.
Saved model dates describe the published run. Coverage describes one explicit
read transaction against the currently installed database and may differ.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .final_county import ALIASES as COUNTY_ALIASES, configurations
from .final_zip import ALIASES as ZIP_ALIASES, competitive_specifications


SCHEMA_VERSION = 1
KEY = ["geo_level", "geo_id", "outcome", "selection_horizon"]
FINANCE_VARIABLES = {
    "hmda_median_downpayment_rate_monthly_rt": "M6",
    "acs_mortgage_debt_service_to_income_monthly_rt": "M5_deferred_alternative",
    "acs_implied_first_mortgage_balance_raw_monthly_rt": "M7",
    "acs_implied_first_mortgage_balance_cal_monthly_rt": "M7_unavailable_alternative",
    "acs_implied_owner_occupied_home_equity_all_monthly_rt": "deferred_equity",
}


def _clean(value):
    if value is None or pd.isna(value) or str(value).lower() in {"nan", "nat", "none", ""}:
        return None
    return str(value)


def _month(value):
    return str(pd.Period(value, "M")) if _clean(value) else None


def retrieval_times(value):
    """Keep UTC and local dates distinct; do not invent a missing timezone."""
    if not _clean(value):
        return {"retrieved_at_utc": None, "retrieved_at_local": None}
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError("Retrieval timestamp lacks an explicit timezone")
    return {"retrieved_at_utc": stamp.tz_convert("UTC").isoformat(),
            "retrieved_at_local": stamp.tz_convert("America/Los_Angeles").isoformat()}


def completed_observations(frame, as_of, date_column="observation_date"):
    """A future month-end label is not a completed monthly observation."""
    if frame.empty:
        return frame.copy()
    dates = pd.to_datetime(frame[date_column])
    if not dates.dt.is_month_end.all():
        raise ValueError("Monthly inputs contain a non-month-end observation label")
    return frame.loc[dates.le(pd.Timestamp(as_of)) & frame.value.notna() &
                     np.isfinite(frame.value)].copy()


def joint_endpoint(series_by_alias, required):
    """Latest simultaneous observation, NULL if *any* required series is absent.

    This is an endpoint candidate, never an assertion of continuous history or
    model estimability. Sets must contain completed, nonmissing monthly dates.
    """
    missing = [alias for alias in required if not series_by_alias.get(alias)]
    if missing:
        return None, missing
    common = set.intersection(*(set(series_by_alias[a]) for a in required))
    return (max(common) if common else None), []


def training_window(start, end, saved_levels=None, saved_responses=None):
    start, end = pd.Period(start, "M"), pd.Period(end, "M")
    levels = end.ordinal - start.ordinal + 1
    if levels <= 0:
        raise ValueError("Saved training period is reversed")
    if _clean(saved_levels) and int(float(saved_levels)) != levels:
        raise ValueError("Saved level count disagrees with saved training dates")
    return {"saved_training_start": str(start), "saved_training_end": str(end),
            "saved_level_months": levels,
            "saved_response_rows": int(float(saved_responses)) if _clean(saved_responses) else None}


def _source_geo(geo_level, geo_id, alias):
    if alias == "m":
        return "US"
    if alias == "c":
        return "METRO_31080"
    return "COUNTY_06037" if geo_level == "zip" and alias not in {"p", "r"} else geo_id


def _read_csv(path):
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _coverage(group, as_of):
    observed = group.loc[group.value.notna() & np.isfinite(group.value)].sort_values("observation_date")
    complete = completed_observations(group, as_of).sort_values("observation_date")
    dates = set(pd.to_datetime(complete.observation_date).dt.to_period("M").astype(str))
    return {"first_nonmissing_month": _month(observed.observation_date.min()) if len(observed) else None,
            "latest_stored_nonmissing_month": _month(observed.observation_date.max()) if len(observed) else None,
            "latest_completed_nonmissing_month": _month(complete.observation_date.max()) if len(complete) else None,
            "stored_nonmissing_count": len(observed),
            "unfinished_month_observations": int(len(observed) - len(complete)),
            "completed_month_set": dates,
            "latest_completed_row": complete.iloc[-1] if len(complete) else None}


def _provenance(row):
    fields = ["source_id", "source_vintage", "source_filename", "checksum_sha256",
              "provider_last_updated", "provider_release_date", "provider_release_date_status",
              "source_publication_date", "publication_date_status", "source_last_updated"]
    result = {name: _clean(row.get(name)) if row is not None else None for name in fields}
    result.update(retrieval_times(row.get("retrieved_at") if row is not None else None))
    status = result["provider_release_date_status"]
    result["provider_release_date_verified"] = bool(result["provider_release_date"] and status in {
        "embedded_in_official_workbook", "verified_official_publication", "verified"})
    result["verified_provider_release_date"] = result["provider_release_date"] if result["provider_release_date_verified"] else None
    result["provider_release_metadata_note"] = "File-specific metadata; retrieval/vintage is not a publication date"
    return result


def _saved_fit_map(forecasts):
    result = {}
    for key, group in forecasts.groupby(KEY, dropna=False):
        for name in ["train_start", "origin_month", "spec_id", "estimator"]:
            if group[name].nunique() != 1:
                raise ValueError("Ambiguous saved fit for " + str(key) + ":" + name)
        row = group.iloc[0]
        response = _clean(row.get("response_rows")) or _clean(row.get("response_months"))
        result[key] = training_window(row.train_start, row.origin_month, row.get("level_months"), response)
    return result


def _source_freshness(facts, finance, calendar, as_of, audited_at):
    schedules = {source_id: entry for entry in calendar.get("sources", []) for source_id in entry["source_ids"]}
    rows = []
    for (source, variable, frequency), group in facts.groupby(["source_id", "variable_id", "final_frequency"]):
        observed = group[group.value.notna()].sort_values("observation_date")
        if observed.empty:
            continue
        complete = completed_observations(group, as_of) if frequency == "monthly" else observed[pd.to_datetime(observed.observation_date).le(pd.Timestamp(as_of))]
        latest = observed.iloc[-1]
        row = dict(source_id=source, variable_id=variable, coverage_type="canonical_fact_observations",
                   final_frequency=frequency, geographies_with_nonmissing_data=observed.geo_id.nunique(),
                   earliest_nonmissing_date=str(pd.Timestamp(observed.observation_date.min()).date()),
                   latest_stored_nonmissing_date=str(pd.Timestamp(observed.observation_date.max()).date()),
                   latest_completed_observation_date=str(pd.Timestamp(complete.observation_date.max()).date()) if len(complete) else None,
                   incomplete_future_label_rows=int(len(observed)-len(complete)),
                   latest_geography_endpoint_min=str(pd.Timestamp(observed.groupby("geo_id").observation_date.max().min()).date()),
                   endpoint_note="Maximum endpoint is not coverage for every geography; consult model_input_freshness",
                   audited_at_utc=audited_at)
        row.update(_provenance(latest))
        row["source_id"] = source
        row["retrieved_at_min_utc"] = _clean(observed.retrieved_at.min())
        row["retrieved_at_max_utc"] = _clean(observed.retrieved_at.max())
        rows.append(row)
    # Finance lineage is explicitly a derived-table record, not canonical annual
    # fact coverage or proof that every supporting source was recently refreshed.
    for source in ["census_acs5_finance", "census_acs5_pums_housing_ca", "census_tract_to_puma_2020", "cfpb_hmda_modified_lar"]:
        subset = finance[finance.source_id.fillna("").str.split("|").apply(lambda ids: source in ids)]
        if subset.empty:
            continue
        rows.append(dict(source_id=source, variable_id="finance_lineage_components", coverage_type="derived_finance_lineage_only",
                         final_frequency="annual_or_multiyear_source_carried_to_monthly_rows",
                         earliest_nonmissing_date=None, latest_stored_nonmissing_date=None,
                         latest_completed_observation_date=None,
                         underlying_period_start_min=_clean(subset.source_period_start.min()),
                         underlying_period_end_max=_clean(subset.source_period_end.max()),
                         retrieved_at_max_utc=_clean(subset.retrieved_at.max()),
                         endpoint_note="Composite lineage dates cannot establish an individual component's latest available release; inspect financing_data_freshness",
                         audited_at_utc=audited_at))
    for row in rows:
        schedule = schedules.get(row["source_id"], {})
        for name in ["cadence", "publication_lag_description", "most_recent_provider_release_date",
                     "most_recent_provider_reference_period", "most_recent_provider_release_status",
                     "next_scheduled_release", "next_release_time", "next_reference_period",
                     "next_reference_period_status", "expected_release_window", "schedule_status", "limitations"]:
            row["calendar_"+name] = schedule.get(name)
        row["calendar_official_urls"] = "|".join(schedule.get("official_urls", []))
        row["calendar_verified_on"] = calendar.get("verified_on")
        row["calendar_is_proof_of_local_ingestion"] = False
        published = schedule.get("most_recent_provider_release_status") == "published_official_release_verified"
        retrieval = _clean(row.get("retrieved_at_max_utc"))
        release = schedule.get("most_recent_provider_release_date")
        row["verified_provider_publication_after_latest_local_retrieval_date"] = (
            pd.Timestamp(release).date() > pd.Timestamp(retrieval).tz_convert("America/Los_Angeles").date()
            if published and release and retrieval else None)
        row["refresh_availability_note"] = "A later verified provider publication warrants a refresh check; availability of each local series is unverified until ingestion and validation"
    return pd.DataFrame(rows)


def _finance_freshness(root, panel, finance, as_of, audited_at):
    rows = []
    final_config=json.loads((root/"config/forecasting_finalization.json").read_text(encoding="utf-8"))
    final_output=root/final_config["output_directory"]
    m5_fits=_read_csv(final_output/"m5/current_forecasts.csv")
    m5_fits=m5_fits[m5_fits.model_id.eq("M5_payment_20pct")]
    if m5_fits.empty:
        raise ValueError("Retained M5 payment fit evidence is missing")
    for variant in ["20pct", "10pct"]:
        name = "mortgage_payment_"+variant+"_down"
        observed = panel[panel[name].notna()].sort_values("date")
        complete = observed[pd.to_datetime(observed.date).le(pd.Timestamp(as_of))]
        rows.append(dict(family="M5", geo_id="COUNTY_06037", variable_id=name,
                         estimate_variant="assumed_"+variant+"_down", stored_rows=len(panel), nonmissing_rows=len(observed),
                         distinct_values=observed[name].nunique(), first_nonmissing_month=_month(observed.date.min()) if len(observed) else None,
                         latest_stored_nonmissing_month=_month(observed.date.max()) if len(observed) else None,
                         latest_completed_nonmissing_month=_month(complete.date.max()) if len(complete) else None,
                         underlying_inputs="Redfin median_sale_price|PMMS completed-month average",
                         actual_monthly_household_measurement=False,
                         estimation_status="retained_20pct_comparison" if variant == "20pct" else "earlier_experiment_only_not_in_current_finalization",
                         saved_fit_start="|".join(sorted(m5_fits.level_start.unique())) if variant == "20pct" else None,
                         saved_fit_origins="|".join(sorted(m5_fits.origin.unique())) if variant == "20pct" else None,
                         saved_level_months="|".join(sorted(m5_fits.level_months.unique())) if variant == "20pct" else None,
                         saved_response_rows="|".join(sorted(m5_fits.n_response.unique())) if variant == "20pct" else None,
                         limitation="Assumed amortizing payment scenario; joint model endpoint also requires Zillow price. 10% was not rerun in the final retained comparison.",
                         audited_at_utc=audited_at))
    jobs_path=final_output/"m7/jobs.csv"
    jobs=_read_csv(jobs_path) if jobs_path.exists() else pd.DataFrame()
    for (variable, variant), group in finance.groupby(["variable_id", "estimate_variant"]):
        observed=group[group.value.notna()].sort_values("month")
        complete=observed[pd.to_datetime(observed.month).le(pd.Timestamp(as_of))]
        latest=group.sort_values("month").iloc[-1]
        family=FINANCE_VARIABLES[variable]
        is_raw=variable=="acs_implied_first_mortgage_balance_raw_monthly_rt"
        origins=sorted(jobs.origin_month.unique()) if is_raw and len(jobs) else []
        row=dict(family=family, geo_id="COUNTY_06037", variable_id=variable, estimate_variant=variant,
                 stored_rows=len(group), nonmissing_rows=len(observed), distinct_values=observed.value.nunique(),
                 first_nonmissing_month=_month(observed.month.min()) if len(observed) else None,
                 latest_stored_nonmissing_month=_month(observed.month.max()) if len(observed) else None,
                 latest_completed_nonmissing_month=_month(complete.month.max()) if len(complete) else None,
                 stored_last_row_month=_month(group.month.max()),
                 underlying_period_start=_clean(group.source_period_start.min()),
                 underlying_period_end=_clean(group.source_period_end.max()),
                 information_cutoff_date=_clean(group.information_cutoff_date.max()),
                 source_id=_clean(latest.source_id), source_vintage=_clean(latest.source_vintage),
                 source_filename=_clean(latest.source_filename), checksum_sha256=_clean(latest.checksum_sha256),
                 recorded_release_date=_clean(group.release_date.max()), source_release_dates=_clean(latest.source_release_dates),
                 availability_date=_clean(latest.availability_date), availability_date_basis=_clean(latest.availability_date_basis),
                 monthly_method=_clean(latest.monthly_method), construction_method=_clean(latest.construction_method),
                 is_carried_forward=bool(latest.is_carried_forward), is_scenario=bool(latest.is_scenario),
                 actual_monthly_household_measurement=False,
                 estimation_status="exploratory_hindsight_only_excluded_from_selection" if is_raw else "discontinued_not_estimated" if family=="M6" else "not_estimated_in_current_finalization",
                 saved_fit_start="|".join(sorted(jobs.train_start.unique())) if origins else None,
                 saved_fit_origins="|".join(origins) if origins else None,
                 construction_cutoff_after_saved_origins=bool(origins and any(pd.Period(latest.information_cutoff_date,"M")>pd.Period(o,"M") for o in origins)),
                 limitation="No nonmissing values: row labels are not usable coverage" if observed.empty else "Annual or multiyear benchmark carried/modelled monthly; cutoff safety is not historical-origin availability",
                 audited_at_utc=audited_at)
        row.update(retrieval_times(group.retrieved_at.max()))
        rows.append(row)
    return pd.DataFrame(rows)


def build(root: Path, out: Path) -> dict:
    """Generate the documented freshness CSV schema from a read-only snapshot."""
    root, out = Path(root), Path(out)
    current = root/"output/forecasting/current"
    calendar_path = root/"config/source_release_calendar.json"
    calendar = json.loads(calendar_path.read_text(encoding="utf-8"))
    as_of = calendar["client_as_of"]
    choices = _read_csv(current/"current_model_choices.csv")
    forecasts = _read_csv(current/"current_forecasts.csv")
    imputed = _read_csv(current/"imputed_inputs.csv")
    if choices.duplicated(KEY).any():
        raise ValueError("Duplicate selected geography/target/horizon")
    saved_fits = _saved_fit_map(forecasts)
    configs = {c["spec_id"]: c for c in configurations()+competitive_specifications()}
    aliases = dict(COUNTY_ALIASES) | dict(ZIP_ALIASES)
    variables = sorted(set(aliases.values()) | {"median_sale_price", "mortgage_rate_30y_weekly"})
    with duckdb.connect(str(root/"database/housing.duckdb"), read_only=True) as con:
        con.execute("BEGIN TRANSACTION")
        audited_at = datetime.now(timezone.utc).isoformat()
        fact_count, fact_hash = con.execute("SELECT count(*),bit_xor(hash(f)) FROM analytics.fact_housing_observation f").fetchone()
        facts = con.execute("""SELECT f.*,m.provider_release_date,m.provider_release_date_status,
            m.source_publication_date,m.publication_date_status,m.source_last_updated
            FROM analytics.fact_housing_observation f LEFT JOIN raw.file_manifest m
            ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
              =(m.source_id,m.data_vintage,m.retrieved_at,m.source_filename,m.checksum_sha256)
            WHERE f.variable_id IN (SELECT unnest(?))""", [variables]).df()
        panel = con.execute("SELECT * FROM analytics.county_monthly_panel WHERE county_fips='06037'").df()
        finance = con.execute("SELECT * FROM analytics.housing_finance_monthly_rt WHERE county_fips='06037' AND variable_id IN (SELECT unnest(?))", [list(FINANCE_VARIABLES)]).df()
        con.execute("COMMIT")
    if facts.duplicated(["geo_id", "variable_id", "observation_date"]).any():
        raise ValueError("Duplicate fact keys or ambiguous exact provenance join")
    monthly=facts[facts.final_frequency.eq("monthly")]
    cache = {key:_coverage(group,as_of) for key,group in monthly.groupby(["geo_id", "variable_id"])}
    empty = _coverage(monthly.iloc[:0], as_of)
    preservation = json.loads((current/"canonical_preservation.json").read_text(encoding="utf-8"))
    matches_saved = fact_count == preservation["after_fact_count"] and str(fact_hash) == str(preservation["after_fact_hash"])
    period_rows, input_rows = [], []
    for choice in choices.to_dict("records"):
        key = tuple(choice[k] for k in KEY)
        if key not in saved_fits:
            raise ValueError("Selected model has no saved forecast fit: "+str(key))
        fit = saved_fits[key]
        sid = _clean(choice.get("source_spec_id")) or choice["spec_id"]
        if sid not in configs:
            raise ValueError("Unknown saved parent specification: "+sid)
        cohort = configs[sid]["variables"]
        actual = cohort if choice["estimator"] == "BVAR" else [choice["outcome"]]
        sets, alias_coverage = {}, {}
        for alias in set(cohort) | set(actual):
            source_geo = _source_geo(choice["geo_level"], choice["geo_id"], alias)
            cov = cache.get((source_geo, aliases[alias]), empty)
            alias_coverage[alias] = cov
            sets[alias] = cov["completed_month_set"]
        endpoint, missing = joint_endpoint(sets, actual)
        parent_endpoint, parent_missing = joint_endpoint(sets, cohort)
        bottlenecks = [a for a in actual if alias_coverage[a]["latest_completed_nonmissing_month"] == endpoint] if endpoint else []
        parent_bottlenecks = [a for a in cohort if alias_coverage[a]["latest_completed_nonmissing_month"] == parent_endpoint] if parent_endpoint else []
        issue = _clean(choice.get("issue_date")) or as_of
        base={k:choice[k] for k in KEY} | dict(spec_id=choice["spec_id"], estimator=choice["estimator"], family=choice["family"],
             actual_variables="|".join(actual), cohort_variables="|".join(cohort), source_spec_id=sid,
             issue_date=issue, **fit)
        periods=base | dict(latest_complete_joint_candidate_endpoint=endpoint,
            latest_joint_candidate_status="required_series_absent" if missing else "no_common_completed_month" if endpoint is None else "completed_endpoint_only_not_model_approval",
            parent_cohort_joint_candidate_endpoint=parent_endpoint, bottleneck_aliases="|".join(bottlenecks),
            parent_cohort_bottleneck_aliases="|".join(parent_bottlenecks), missing_required_aliases="|".join(missing),
            missing_parent_cohort_aliases="|".join(parent_missing),
            benchmark_parent_endpoint_constraint=choice["estimator"]!="BVAR" and bool(endpoint and parent_endpoint and endpoint>parent_endpoint),
            benchmark_parent_endpoint_note="Saved benchmark dates may inherit the matched comparison cohort; its own target-only data can be newer" if choice["estimator"]!="BVAR" else None,
            march_2027_steps_from_saved_origin=pd.Period("2027-03","M").ordinal-pd.Period(fit["saved_training_end"],"M").ordinal,
            march_2027_steps_from_issue_month=pd.Period("2027-03","M").ordinal-pd.Period(issue,"M").ordinal,
            saved_origin_age_calendar_months=pd.Period(issue,"M").ordinal-pd.Period(fit["saved_training_end"],"M").ordinal,
            endpoint_is_full_contiguity_or_model_approval=False,
            saved_run_matches_live_canonical_facts=matches_saved, live_audited_at_utc=audited_at)
        period_rows.append(periods)
        for alias in actual:
            source_geo=_source_geo(choice["geo_level"],choice["geo_id"],alias)
            cov=alias_coverage[alias]
            interpolation_used=str(choice.get("interpolation_used","")).lower()=="true"
            cells=imputed[(imputed.geo_id==source_geo)&(imputed.variable_id==aliases[alias])&
                          imputed.month.between(fit["saved_training_start"],fit["saved_training_end"])] if interpolation_used else imputed.iloc[:0]
            expected_months=set(pd.period_range(fit["saved_training_start"],fit["saved_training_end"],freq="M").astype(str))
            canonical_missing=sorted(expected_months-cov["completed_month_set"])
            row=base | {k:v for k,v in cov.items() if k not in {"completed_month_set","latest_completed_row"}} | dict(
                alias=alias, variable_id=aliases[alias], source_geo_id=source_geo,
                is_shared_geography_control=source_geo!=choice["geo_id"],
                imputed_training_cell_count=len(cells), imputed_training_months="|".join(cells.month),
                live_canonical_missing_month_count_in_saved_window=len(canonical_missing),
                live_canonical_missing_months_in_saved_window="|".join(canonical_missing),
                original_observations_changed=False, live_audited_at_utc=audited_at,
                saved_run_matches_live_canonical_facts=matches_saved,
                provenance_scope="Latest completed live input; does not silently relabel saved-run provenance if database changed")
            row.update(_provenance(cov["latest_completed_row"]))
            input_rows.append(row)
    frames={"selected_model_data_periods.csv":pd.DataFrame(period_rows),
            "model_input_freshness.csv":pd.DataFrame(input_rows),
            "source_freshness.csv":_source_freshness(facts,finance,calendar,as_of,audited_at),
            "financing_data_freshness.csv":_finance_freshness(root,panel,finance,as_of,audited_at)}
    out.mkdir(parents=True,exist_ok=True)
    for name, frame in frames.items():
        frame.to_csv(out/name,index=False)
    manifest=dict(schema_version=SCHEMA_VERSION,as_of_local_date=as_of,timezone="America/Los_Angeles",
        read_transaction_started_at_utc=audited_at,database="database/housing.duckdb",database_read_only=True,
        canonical_fact_count=fact_count,canonical_fact_hash=str(fact_hash),
        saved_run_matches_live_canonical_facts=matches_saved,
        saved_preservation_fact_count=preservation["after_fact_count"],saved_preservation_fact_hash=str(preservation["after_fact_hash"]),
        source_release_calendar="config/source_release_calendar.json",calendar_sha256=_sha(calendar_path),
        saved_current_inputs={name:_sha(current/name) for name in ["current_model_choices.csv","current_forecasts.csv","imputed_inputs.csv","canonical_preservation.json"]},
        files={name:dict(rows=len(frame),columns=list(frame.columns),sha256=_sha(out/name)) for name,frame in frames.items()},
        limitations=["Coverage reflects one read-only transaction; a concurrent refresh may publish later.",
            "Latest simultaneous completed month is an endpoint candidate, not proof of gap-free training or estimability.",
            "Calendar publication dates are separate from file-specific release metadata and do not prove local ingestion.",
            "Training periods come from saved fits, not the entire stored history; benchmarks consume only their target.",
            "October 2025 macro interpolation remains a documented model-layer assumption, never a provider observation.",
            "M6 was not estimated; M7 is a hindsight exploratory comparison, not a current selected forecast."])
    manifest["field_definitions"]={
        "latest_complete_joint_candidate_endpoint":"Latest nonmissing completed month simultaneously available for every ACTUAL estimator input. NULL if any input is absent; internal gaps are not approved.",
        "parent_cohort_joint_candidate_endpoint":"Latest simultaneous completed month for the original comparison family's input set. A target-only benchmark may inherit this earlier endpoint in the saved run.",
        "saved_training_start/saved_training_end":"Actual expanding training sample from saved current fits, not database-wide coverage.",
        "saved_level_months/saved_response_rows":"Monthly level sample length versus saved regression response rows after transformation and holdback; no re-estimation.",
        "first_nonmissing_month":"Earliest stored nonmissing value for that exact variable and source geography; this does not assert uninterrupted history.",
        "latest_stored_nonmissing_month":"Latest nonmissing month label including unfinished future month-end aggregates.",
        "latest_completed_nonmissing_month":"Latest nonmissing month-end on or before the configured local as-of date.",
        "source_vintage/retrieved_at_utc/retrieved_at_local":"Source provenance of the latest completed LIVE input row; not necessarily a provider publication date or saved-run vintage if canonical identity changed.",
        "calendar_*":"Official publication schedule checked separately; not proof of individual file freshness or successful local ingestion.",
        "imputed_training_cell_count":"Saved authorized model-layer interpolation cells for this actual input inside the saved training period; repeated across model policies, not distinct newly fabricated source cells.",
        "live_canonical_missing_months_in_saved_window":"Observed-only current database gaps in the saved model sample; the documented interpolation layer can cover an authorized gap without modifying these facts.",
        "saved_run_matches_live_canonical_facts":"Whole canonical fact count/hash equality with the saved preservation audit; finance derived tables are separately audited and are not included in that fact identity."}
    (out/"model_freshness_manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path.cwd())
    parser.add_argument("--output",type=Path,default=Path("output/forecasting/model_scorecard_2026_12_10"))
    args=parser.parse_args()
    result=build(args.root,args.output)
    print(json.dumps({"database_read_only":True,"saved_run_matches_live_canonical_facts":result["saved_run_matches_live_canonical_facts"],
                      "files":{name:value["rows"] for name,value in result["files"].items()}},indent=2))


if __name__ == "__main__":
    main()
