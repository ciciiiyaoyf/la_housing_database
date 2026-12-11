"""CSV evidence assembly for fixed-design county and ZIP forecasts.

This module computes paired accuracy and exports saved forecast evidence. It
contains no document, narrative-report, chart or page rendering.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

LABELS = {"p": "Home value (ZHVI)", "r": "Rent (ZORI)", "i": "Inventory", "s": "Homes sold"}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def primary_summary(out):
    """One row per geography/outcome/horizon, with paired validation/assessment."""
    z = pd.read_csv(out / "zip/selected_models.csv")
    zm = pd.read_csv(out / "zip/matched_metrics.csv")
    zspec = pd.read_csv(out / "zip/model_specifications.csv").set_index("spec_id")
    rows = []
    for r in z.itertuples():
        later = zm[(zm.geo_id == r.geo_id) & (zm.spec_id == r.source_spec_id)
                   & (zm.estimator == r.estimator) & (zm.outcome == r.outcome)
                   & (zm.horizon == r.horizon) & (zm.phase == "retrospective")]
        a = later.iloc[0] if len(later) else None
        cfg = zspec.loc[r.spec_id]
        rows.append(dict(geography_level="postal_zip", geo_id=r.geo_id, outcome=r.outcome,
                         outcome_name=LABELS[r.outcome], horizon=r.horizon, estimator=r.estimator,
                         family=cfg["family"], preferred_specification=r.spec_id, variables=cfg["variables"],
                         lag=3, prior_lambda=.2 if r.estimator == "BVAR" else np.nan,
                         training_start=r.train_start, latest_joint_input_month=r.latest_joint_month,
                         validation_n=r.n, validation_origins=r.origins, validation_rmse=r.rmse,
                         validation_mae=r.mae, validation_direction_accuracy=r.direction_accuracy,
                         validation_stable=r.stable_all, retrospective_n=a.n if a is not None else 0,
                         retrospective_origins=a.origins if a is not None else "",
                         retrospective_rmse=a.rmse if a is not None else np.nan,
                         retrospective_mae=a.mae if a is not None else np.nan,
                         retrospective_direction_accuracy=a.direction_accuracy if a is not None else np.nan,
                         retrospective_stable=a.stable_all if a is not None else False,
                         current_status=r.current_status, current_reason=r.current_reason,
                         selection_reason="Lowest validation RMSE among complete, stable candidates; price-only cohort for price, price+rent for rent",
                         assessment_role="Previously examined revised-history assessment; not an untouched test", production_ready=False))
    c = pd.read_csv(out / "county/selected_model_assessment.csv")
    operational = pd.read_csv(out / "county/selected_operational_status.csv").set_index(["geo_id", "outcome", "horizon"])
    for r in c.itertuples():
        op = operational.loc[(r.geo_id, r.outcome, r.horizon)]
        rows.append(dict(geography_level="county", geo_id=r.geo_id, outcome=r.outcome,
                         outcome_name=LABELS[r.outcome], horizon=r.horizon, estimator=r.estimator,
                         family=r.family if r.estimator == "BVAR" else r.estimator,
                         preferred_specification=r.spec_id if r.estimator == "BVAR" else r.spec_id + "_" + r.estimator + "_" + r.outcome,
                         variables=r.variables if r.estimator == "BVAR" else r.outcome, lag=3,
                         prior_lambda=.2 if r.estimator == "BVAR" else np.nan,
                         training_start=r.train_start, latest_joint_input_month=op.common_endpoint,
                         validation_n=r.n_validation, validation_origins=r.origins_validation,
                         validation_rmse=r.rmse_validation, validation_mae=r.mae_validation,
                         validation_direction_accuracy=r.directional_accuracy_validation,
                         validation_stable=r.stable_all_validation, retrospective_n=r.n_retrospective,
                         retrospective_origins=r.origins_retrospective, retrospective_rmse=r.rmse_retrospective,
                         retrospective_mae=r.mae_retrospective,
                         retrospective_direction_accuracy=r.directional_accuracy_retrospective,
                         retrospective_stable=r.stable_all_retrospective,
                         current_status=op.status, current_reason=op.reason, selection_reason=r.selection_basis,
                         assessment_role="Previously examined revised-history assessment; not an untouched test", production_ready=False))
    result = pd.DataFrame(rows).sort_values(["geography_level", "geo_id", "outcome", "horizon"])
    operational_path = out / "operational/operational_selected_models.csv"
    if operational_path.exists():
        operational = pd.read_csv(operational_path).rename(columns={"selection_horizon": "horizon"})
        names = {"spec_id": "operational_specification", "estimator": "operational_estimator",
                 "variables": "operational_variables", "current_origin": "operational_origin",
                 "validation_rmse": "operational_validation_rmse", "validation_mae": "operational_validation_mae"}
        keys = ["geo_id", "outcome", "horizon"]
        cols = keys + list(names) + ["fallback_applied", "operational_status", "rent_join_review_flag", "march_2027_horizon"]
        result = result.merge(operational[cols].rename(columns=names), on=keys, how="left", validate="one_to_one")
    result.to_csv(out / "final_summary_table.csv", index=False)
    return result


def matched_bvar_comparisons(metrics: pd.DataFrame, geography: str) -> pd.DataFrame:
    """Choose a BVAR on validation only, then compare like-for-like errors.

    This answers whether the best validation-eligible BVAR beats each simpler
    estimator. It does not reselect a family using retrospective performance.
    """
    data = metrics.copy()
    if 'cohort' in data:
        data = data[((data.outcome == 'r') & (data.cohort == 'price_rent')) |
                    ((data.outcome != 'r') & (data.cohort == 'price_only'))]
    else:
        rent = data.spec_id.str.contains('price_rent')
        data = data[((data.outcome == 'r') & rent) | ((data.outcome == 'p') & ~rent)]
    keys = ['geo_id', 'outcome', 'horizon']
    candidate = data[(data.phase == 'validation') & (data.estimator == 'BVAR') &
                     data.stable_all & data.n.eq(5)].copy()
    candidate = candidate[candidate.origins.eq('2020-12|2021-03|2021-06|2021-09|2021-12')]
    candidate = candidate.sort_values(['rmse', 'mae', 'spec_id'], kind='stable').drop_duplicates(keys)
    rows = []
    for chosen in candidate.itertuples():
        same_target = ((data.geo_id == chosen.geo_id) & (data.outcome == chosen.outcome) &
                       (data.horizon == chosen.horizon))
        if geography == 'postal_zip':
            # ZIP output stores the identical univariate benchmarks once under
            # M1; exact start and origin checks below establish comparability.
            cohort = 'price_rent' if chosen.outcome == 'r' else 'price_only'
            benchmark_id = 'M1_shared_county_' + cohort
            spec_filter = ((data.estimator == 'BVAR') & (data.spec_id == chosen.spec_id)) | (
                data.estimator.isin(['AR3','NAIVE']) & (data.spec_id == benchmark_id))
        else:
            spec_filter = data.spec_id == chosen.spec_id
        cell = data[same_target & spec_filter]
        for phase, required in [('validation', 5), ('retrospective', 10)]:
            group = cell[cell.phase == phase].set_index('estimator')
            if not all(e in group.index for e in ['BVAR', 'AR3', 'NAIVE']):
                continue
            if group.index.duplicated().any():
                raise ValueError('Ambiguous matched forecast comparison')
            b, a, n = (group.loc[e] for e in ['BVAR', 'AR3', 'NAIVE'])
            if not (b.n == a.n == n.n == required and b.origins == a.origins == n.origins
                    and b.train_start == a.train_start == n.train_start):
                continue
            rows.append(dict(geography_level=geography, geo_id=chosen.geo_id,
                outcome=chosen.outcome, horizon=chosen.horizon, phase=phase,
                spec_id=chosen.spec_id, n=required, origins=b.origins,
                train_start=b.train_start, bvar_rmse=b.rmse, ar3_rmse=a.rmse,
                naive_rmse=n.rmse, bvar_beats_ar3=bool(b.rmse < a.rmse),
                bvar_beats_naive=bool(b.rmse < n.rmse),
                bvar_beats_both=bool(b.rmse < min(a.rmse, n.rmse)),
                gain_vs_ar3_pct=100*(1-b.rmse/a.rmse) if a.rmse else np.nan,
                gain_vs_naive_pct=100*(1-b.rmse/n.rmse) if n.rmse else np.nan,
                bvar_stable_all=bool(b.stable_all),
                selection_basis='BVAR family selected on validation only; matched baseline origins and start'))
    return pd.DataFrame(rows)


def comparison_summary(rows: pd.DataFrame) -> pd.DataFrame:
    return rows.groupby(['geography_level', 'phase', 'outcome', 'horizon']).agg(
        locations=('geo_id', 'nunique'), beats_ar3=('bvar_beats_ar3', 'sum'),
        beats_naive=('bvar_beats_naive', 'sum'), beats_both=('bvar_beats_both', 'sum'),
        median_gain_ar3_pct=('gain_vs_ar3_pct', 'median'),
        median_gain_naive_pct=('gain_vs_naive_pct', 'median'),
        stable_locations=('bvar_stable_all', 'sum')).reset_index()


def export_summary(root: Path, out: Path):
    """Export numeric forecasts, paired accuracy and execution status as CSV."""
    root, out = Path(root), Path(out)
    cfg = read_json(out/'resolved_config.json')
    summary = primary_summary(out)
    zm = pd.read_csv(out/'zip/matched_metrics.csv')
    cm = pd.read_csv(out/'county/metrics.csv')
    cop = pd.read_csv(out/'county/selected_operational_status.csv')
    counties = pd.read_csv(out/'county/county_universe_and_exclusions.csv', dtype={'county_fips':str})
    zp = pd.read_csv(out/'operational/current_forecasts.csv')
    cp = pd.read_csv(out/'county/current_forecasts.csv')
    m7 = pd.read_csv(out/'m7/matched_comparison.csv')
    zs = read_json(out/'zip/summary.json')
    pairs = pd.concat([matched_bvar_comparisons(zm, 'postal_zip'),
                       matched_bvar_comparisons(cm, 'county')], ignore_index=True)
    pairs.to_csv(out/'bvar_vs_baselines_by_location.csv', index=False)
    performance = comparison_summary(pairs)
    performance.to_csv(out/'bvar_vs_baselines_summary.csv', index=False)

    previous_path = root/cfg['previous_output_directory']/'final_summary_table.csv'
    keys = ['geography_level', 'geo_id', 'outcome', 'horizon']
    prior = (pd.read_csv(previous_path) if previous_path.exists() else
             pd.DataFrame(columns=summary.columns))
    compare = prior.merge(summary, on=keys, how='outer', suffixes=('_previous', '_updated'), indicator=True)
    compare['selection_changed'] = compare['_merge'].eq('both') & (
        compare.preferred_specification_previous.ne(compare.preferred_specification_updated) |
        compare.estimator_previous.ne(compare.estimator_updated))
    compare['comparison_status'] = compare['_merge'].astype(str) if previous_path.exists() else 'previous_delivery_not_provisioned'
    compare.to_csv(out/'previous_run_comparison.csv', index=False)

    march_zip = zp[zp.target_month.eq('2027-03')].copy()
    march_county = cp[cp.target_month.eq('2027-03')].copy()
    march_county['selection_horizon'] = 12
    march_county['forecast'] = march_county.predicted
    march_county['origin_month'] = march_county.origin
    march_county['geo_level'] = 'county'
    march_county['train_start'] = march_county.train_start
    march_county['target_purpose'] = 'March 2027; county 12-month validation policy'
    march = pd.concat([march_zip, march_county], ignore_index=True)
    march.to_csv(out/'march_2027_selected_forecasts.csv', index=False)

    status_rows = [
        ['ZIP comparison and selection','Completed',f"{zs['universe_zips']} reference ZIPs screened; {zs['price_selected_zips']} price and {zs['rent_selected_zips']} rent ZIPs selected.",'Remaining ZIP targets lack complete five-origin validation histories.'],
        ['County comparison and selection','Completed',f"{int(counties.eligible_core.sum())} live-eligible counties; {len(cop)} target/horizon choices.",'Other registered counties lack core data; missing rent cohorts remain excluded.'],
        ['Existing M5 design','Refitted','Only the retained 20%-down payment and two existing controls.','Research comparison; no new financing specification.'],
        ['M6','Discontinued','No estimation, as previously directed.','Annual repeated HMDA measure and fixed-share proxies remain future extensions.'],
        ['Single M7 debt comparison','Refitted',f"Two fixed origins; {len(m7)} outcome/horizon score cells.",'Only two errors per cell; hindsight-only and excluded from selection.'],
        ['March 2027 forecasts','Generated where feasible',f"{len(march_zip)} ZIP policy rows and {len(march_county)} county rows.",'Blocked winners remain explicit; M5 March estimates are separate research comparisons.'],
        ['Native Stata','Inputs and code updated','Static contract and Python point references supplied.','No installed licensed runtime; execution and numerical reconciliation unverified.'],
        ['Untouched future test','Not completed','Historical assessment was already examined.','March 2027 outcomes have not happened; no current forecast accuracy can be measured yet.'],
    ]
    pd.DataFrame(status_rows,columns=['task','status','completed','remaining_or_limitation']).to_csv(out/'task_status.csv',index=False)
    return summary
