"""Structural checks for native homelessness supplements and canonical PIT rows."""

from __future__ import annotations

import pandas as pd

from src.cleaning.hdis import PERIODS, ROLLING_PERIOD, validate_native_frames
from src.common.config import ProjectConfig


HUD_SOURCE = "hud_pit_coc_2007_2025"
LAHSA_SOURCE = "lahsa_pit_coc_2026"
HDIS_SOURCE = "ca_hdis_system_performance"
PIT_IDS = frozenset({
    "hud_pit_overall_homeless_annual",
    "hud_pit_sheltered_homeless_annual",
    "hud_pit_unsheltered_homeless_annual",
})
HDIS_METRICS = {
    "PIT Count": "hud_pit_overall_homeless_annual",
    "M1b": "hud_pit_unsheltered_homeless_annual",
}
KEY = ["observation_date", "geo_id", "variable_id"]
PROVENANCE = [
    "source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256",
]


def homelessness_supplement_failures(
    config: ProjectConfig, fact: pd.DataFrame,
) -> pd.DataFrame:
    """Require complete native artifacts and preserve selected PIT values/nulls."""
    enabled = {source.source_id for source in config.sources if source.enabled}
    if not enabled.intersection({LAHSA_SOURCE, HDIS_SOURCE}):
        return pd.DataFrame()
    failures: list[dict] = []

    def fail(reason: str, source_id: str, detail: object = "") -> None:
        failures.append({"failure_reason": reason, "source_id": source_id, "detail": str(detail)})

    def read(path, source_id: str) -> pd.DataFrame | None:
        if not path.is_file():
            fail("homelessness_required_artifact_missing", source_id, path.relative_to(config.root))
            return None
        try:
            return pd.read_parquet(path)
        except Exception as exc:
            fail("homelessness_artifact_unreadable", source_id, f"{path.name}: {exc}")
            return None

    clean: dict[str, pd.DataFrame] = {}
    required = set(KEY + PROVENANCE + [
        "value", "reported_value", "county_fips", "state_fips", "native_frequency",
        "final_frequency", "is_imputed", "is_interpolated",
    ])
    for source_id in (HUD_SOURCE, LAHSA_SOURCE, HDIS_SOURCE):
        if source_id not in enabled:
            continue
        frame = read(config.root / f"data/clean/{source_id}.parquet", source_id)
        if frame is None:
            continue
        if missing := required - set(frame.columns):
            fail("homelessness_clean_schema", source_id, sorted(missing))
            continue
        clean[source_id] = frame
        if frame.empty or frame.duplicated(KEY).any():
            fail("homelessness_clean_empty_or_duplicate_keys", source_id)
        if source_id == HUD_SOURCE:
            continue  # The HUD-specific validator owns its workbook/count-type rules.
        allowed = PIT_IDS if source_id == LAHSA_SOURCE else set(HDIS_METRICS.values())
        if not set(frame["variable_id"]).issubset(allowed):
            fail("homelessness_unapproved_variable_ids", source_id)
        dates = pd.to_datetime(frame["observation_date"], errors="coerce")
        invalid = (
            ~frame["source_id"].eq(source_id)
            | ~frame["geo_id"].astype("string").str.fullmatch(r"COC_CA-\d{3}", na=False)
            | frame["county_fips"].notna()
            | ~frame["state_fips"].astype("string").eq("06").fillna(False)
            | dates.isna() | dates.dt.strftime("%m-%d").ne("12-31")
            | ~frame["native_frequency"].eq("annual_point_in_time")
            | ~frame["final_frequency"].eq("annual")
            | ~frame["is_imputed"].eq(False) | ~frame["is_interpolated"].eq(False)
        )
        if invalid.any():
            fail("homelessness_frequency_or_geography_mismatch", source_id, int(invalid.sum()))
        if source_id == LAHSA_SOURCE and (
            len(frame) != 3 or not frame["geo_id"].eq("COC_CA-600").all()
            or not dates.dt.year.eq(2026).all() or set(frame["variable_id"]) != PIT_IDS
        ):
            fail("lahsa_pit_2026_scope_mismatch", source_id)
        for column in PROVENANCE:
            if frame[column].isna().any() or frame[column].astype("string").str.strip().eq("").any():
                fail("homelessness_missing_provenance", source_id, column)
        if not frame["checksum_sha256"].astype("string").str.fullmatch(r"[0-9a-f]{64}", na=False).all():
            fail("homelessness_invalid_checksum", source_id)
        values = pd.to_numeric(frame["value"], errors="coerce")
        reported = pd.to_numeric(frame["reported_value"], errors="coerce")
        if values.lt(0).any() or not (values.eq(reported) | (values.isna() & reported.isna())).all():
            fail("homelessness_reported_value_or_sign_mismatch", source_id)

    if HDIS_SOURCE in enabled:
        native = read(config.root / "data/interim/ca_hdis_system_performance_native.parquet", HDIS_SOURCE)
        dictionary = read(config.root / "data/interim/ca_hdis_system_performance_dictionary.parquet", HDIS_SOURCE)
        native_required = {"_id", "Location", "Metric", "native_geography_level", "native_geo_id", *PERIODS, *PROVENANCE}
        has_rolling = native is not None and ROLLING_PERIOD in native
        native_periods = (*PERIODS, ROLLING_PERIOD) if has_rolling else PERIODS
        missing_tokens = {"N/A", ""} if has_rolling else {"N/A"}
        if native is not None:
            if missing := native_required - set(native.columns):
                fail("hdis_native_schema", HDIS_SOURCE, sorted(missing))
            else:
                if native.empty or native.duplicated(["Location", "Metric"]).any() or native["_id"].duplicated().any():
                    fail("hdis_native_duplicate_or_empty_keys", HDIS_SOURCE)
                expected_metrics = {"M1a", "M1b", "M2", "M3", "M4", "M5", "M6", "PIT Count"}
                if any(set(group["Metric"]) != expected_metrics for _, group in native.groupby("Location")):
                    fail("hdis_native_metric_coverage", HDIS_SOURCE)
                geography_valid = (
                    (native["native_geography_level"].eq("coc") & native["native_geo_id"].astype("string").str.fullmatch(r"COC_CA-\d{3}", na=False))
                    | (native["native_geography_level"].eq("county") & native["native_geo_id"].eq("06037") & native["Location"].eq("Los Angeles County"))
                    | (native["native_geography_level"].eq("state") & native["native_geo_id"].eq("06") & native["Location"].eq("California"))
                )
                if not geography_valid.all():
                    fail("hdis_native_geography_mismatch", HDIS_SOURCE)
                if HDIS_SOURCE in clean:
                    expected_rows = []
                    for row in native.loc[native["native_geography_level"].eq("coc") & native["Metric"].isin(HDIS_METRICS)].to_dict("records"):
                        for year, period in zip(range(2020, 2026), PERIODS, strict=True):
                            raw = row[period]
                            try:
                                value = float("nan") if raw in missing_tokens else float(raw)
                            except (TypeError, ValueError):
                                fail("hdis_native_unsupported_value", HDIS_SOURCE, f"{row['Location']}/{period}")
                                value = float("nan")
                            expected_rows.append({
                                "observation_date": pd.Timestamp(year, 12, 31),
                                "geo_id": row["native_geo_id"], "variable_id": HDIS_METRICS[row["Metric"]],
                                "value": value,
                            })
                    expected = pd.DataFrame(expected_rows, columns=KEY + ["value"])
                    actual = clean[HDIS_SOURCE][KEY + ["value"]]
                    if expected.duplicated(KEY).any() or actual.duplicated(KEY).any():
                        fail("hdis_native_clean_duplicate_keys", HDIS_SOURCE)
                    else:
                        compare = expected.merge(actual, on=KEY, how="outer", suffixes=("_expected", "_actual"), indicator=True)
                        equal = compare["value_expected"].eq(compare["value_actual"]) | (compare["value_expected"].isna() & compare["value_actual"].isna())
                        if (~equal | compare["_merge"].ne("both")).any():
                            fail("hdis_native_clean_values_or_missingness", HDIS_SOURCE)
        if dictionary is not None:
            if not {"column", "type", "label", "description"}.issubset(dictionary.columns):
                fail("hdis_dictionary_schema", HDIS_SOURCE)
            elif dictionary["column"].duplicated().any() or set(dictionary["column"]) != {"Location", "Metric", *native_periods}:
                fail("hdis_dictionary_missing_or_duplicate_fields", HDIS_SOURCE)
            elif native is not None and native_required.issubset(native.columns):
                # Check all native text fields, including periods outside PIT reconciliation.
                try:
                    validate_native_frames(native, dictionary, native_periods)
                except ValueError as exc:
                    fail("hdis_native_invalid_fields", HDIS_SOURCE, exc)

    if not set(KEY + ["source_id", "value", "reported_value"]).issubset(fact.columns):
        fail("homelessness_fact_schema", "multiple")
        return pd.DataFrame(failures)
    actual = fact.loc[fact["variable_id"].isin(PIT_IDS)].copy()
    if actual.duplicated(KEY).any():
        fail("homelessness_fact_duplicate_keys", "multiple")
        return pd.DataFrame(failures)
    if actual["source_id"].eq(HDIS_SOURCE).any():
        fail("hdis_reporting_year_promoted_to_canonical_pit", HDIS_SOURCE)
    supplemental = fact.loc[fact["source_id"].isin({LAHSA_SOURCE, HDIS_SOURCE})]
    if not set(supplemental["variable_id"]).issubset(PIT_IDS):
        fail("homelessness_unapproved_fact_variables", "multiple")
    # Build expectations from canonical raw-clean providers in explicit order.
    # HDIS remains a source comparison even for an otherwise absent PIT key.
    expected_parts = []
    for source_id in (HUD_SOURCE, LAHSA_SOURCE):
        if source_id in clean:
            candidate = clean[source_id].loc[clean[source_id]["variable_id"].isin(PIT_IDS)].copy()
            expected_parts.append(candidate.sort_values(["source_vintage", "retrieved_at"]).drop_duplicates(KEY, keep="last"))
    if expected_parts:
        expected = pd.concat(expected_parts, ignore_index=True).drop_duplicates(KEY, keep="first")
        columns = KEY + ["source_id", "value", "reported_value"]
        compare = expected[columns].merge(actual[columns], on=KEY, how="outer", suffixes=("_expected", "_actual"), indicator=True)
        mismatch = compare["_merge"].ne("both") | compare["source_id_expected"].ne(compare["source_id_actual"])
        for field in ("value", "reported_value"):
            left, right = compare[f"{field}_expected"], compare[f"{field}_actual"]
            # The integrated fact stores reported_value as provider text across
            # heterogeneous sources; PIT cleaners retain numeric counts.
            left_numeric = pd.to_numeric(left, errors="coerce")
            right_numeric = pd.to_numeric(right, errors="coerce")
            mismatch |= (left.notna() & left_numeric.isna()) | (right.notna() & right_numeric.isna())
            mismatch |= ~(
                left_numeric.eq(right_numeric)
                | (left_numeric.isna() & right_numeric.isna())
            )
        if mismatch.any():
            fail("homelessness_canonical_selection_changed", "multiple", int(mismatch.sum()))
    elif not actual.empty:
        fail("homelessness_fact_without_canonical_clean_source", "multiple")
    return pd.DataFrame(failures)
