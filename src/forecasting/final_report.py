"""Create a beginner-oriented, source-linked report of finalization artifacts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
import pandas as pd
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak


LABELS = {"p": "Home value (ZHVI)", "r": "Rent (ZORI)", "i": "Inventory", "s": "Homes sold"}


def number(value, digits=1):
    return "Unavailable" if pd.isna(value) else f"{float(value):,.{digits}f}"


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


def build_report(root: Path, out: Path, *, as_of="2026-12-10"):
    from .refreshed_report import build_report as refreshed_report
    return refreshed_report(root, out, as_of=as_of)


def build_legacy_report(root: Path, out: Path):
    root, out = Path(root), Path(out)
    summary = primary_summary(out)
    zs, cs = read_json(out / "zip/summary.json"), read_json(out / "county/run_summary.json")
    ms, ds = read_json(out / "m5/summary.json"), read_json(out / "m7/run_summary.json")
    zchoices = pd.read_csv(out / "zip/selected_models.csv")
    cchoices = pd.read_csv(out / "county/selected_model_assessment.csv")
    counties = pd.read_csv(out / "county/county_universe_and_exclusions.csv", dtype={"county_fips": str})
    cm = pd.read_csv(out / "county/input_coverage.csv")
    mm = pd.read_csv(out / "m5/retained_metrics.csv")
    debt = pd.read_csv(out / "m7/matched_comparison.csv")
    cop = pd.read_csv(out / "county/selected_operational_status.csv")
    osummary = read_json(out / "operational/summary.json") if (out / "operational/summary.json").exists() else None
    omap = pd.read_csv(out / "operational/operational_selected_models.csv") if osummary else pd.DataFrame()
    qa = read_json(out / "qa_results.json") if (out / "qa_results.json").exists() else None
    zcurrent = pd.read_csv(out / "zip/current_forecasts.csv")
    pages = []

    def page(title, kicker, paragraphs, tables=None, source=""):
        pages.append(dict(title=title, kicker=kicker, paragraphs=paragraphs, tables=tables or [], source=source))

    def table(headers, data, widths=None, caption=""):
        return dict(headers=headers, rows=[[str(x) for x in row] for row in data], widths=widths, caption=caption)

    task_rows = [
        ("Retain M5", "Completed", "Existing 20%-down comparison retained; rate-only and rate+sale-price controls matched. No new 10% or 3.5% run.", "Results remain research evidence, not a deployment winner."),
        ("Discontinue M6", "Completed as directed", "No M6 estimation in this finalization.", "HMDA monthly repeated annual value and sale-price-equivalent cash proxies are future extensions."),
        ("One M7 comparison", "Completed, exploratory", "One raw-debt augmentation versus its matched baseline; four fits across two origins.", "Not eligible for final selection; 12-month sales actuals unavailable."),
        ("LA postal-ZIP selection", "Completed for eligible targets", f"{zs['price_selected_zips']} price ZIPs and {zs['rent_selected_zips']} rent ZIPs have complete five-origin validation choices.", "Inventory and sales have no native calendar-month ZIP outcomes in this design."),
        ("California county selection", "Completed for live eligible counties", f"{cs['eligible_counties']} counties; {cs['selected_assignments']} outcome/horizon choices.", "50 other counties lack nonmissing core observations in live DuckDB."),
        ("Currently runnable winners", "Original choices partly blocked", f"Original ZIP choices: {zs['current_status_counts'].get('blocked_current_fit',0)} blocked; county choices: {int((~cop.current_forecast_available).sum())} blocked.", "Labor/CPI gaps block original models. A separately labeled ZIP fallback map supplies feasible alternatives when available; no missing data are filled."),
        ("Untouched final test", "Not completed", "Earlier retrospective dates had already been examined before this task.", "Freeze choices now and evaluate newly arriving outcomes prospectively; this is an unresolved limitation."),
        ("Native Stata execution", "Not completed", "Native Stata 17 do-files and deterministic Python reference forecasts supplied.", "User reports no local Stata installation; static checks are not execution or numerical reconciliation."),
        ("Broader ZIP expansion", "Deferred", "LA postal ZIPs were prioritized.", "ZIP experiments across other counties were not newly developed in this iteration."),
        ("Production approval", "Not claimed", "Research choices and availability are documented separately.", "Real-time vintage reconstruction, independent final testing and Stata execution remain open."),
    ]
    if qa:
        qa_passed = all(qa.get(key, {}).get("status") == "passed" for key in ["pytest", "pipeline_validate", "end_to_end"])
        task_rows.append(("Project verification", "Completed" if qa_passed else "Needs review",
                          f"pytest: {qa.get('pytest',{}).get('status','not recorded')}; pipeline validation: {qa.get('pipeline_validate',{}).get('status','not recorded')}; end-to-end: {qa.get('end_to_end',{}).get('status','not recorded')}. " + qa.get("pytest",{}).get("note", ""),
                          "Recorded QA logs are the evidence. Native Stata execution remains a separate, unfinished check."))
    status = pd.DataFrame(task_rows, columns=["requirement", "status", "completed_work", "limitation_or_reason"])
    status.to_csv(out / "task_status.csv", index=False)

    page("Housing forecasting finalization", "Research delivery | December 9, 2026", [
        "The work now has a frozen, validation-based choice for each eligible geography, outcome and forecast horizon. A choice means the best candidate under the stated historical comparison rule. It does not mean that the model is production approved, available to run with every current input, or proven superior on an untouched final test.",
        "The central finding is that BVAR is useful for many price forecasts, but it is not the universal winner. The comparison allowed simple AR(3) and no-change forecasts to win. Model family, geography, outcome and horizon all matter. Several historically strong labor/CPI models cannot currently be fitted because their monthly training histories contain gaps.",
        "M5 was retained. M6 was discontinued. One M7 raw-debt comparison was completed and kept exploratory. The project did not add more financing specifications or let them delay the main framework.",
        "All newly estimated county and M7 inputs came from the live DuckDB database. Saved LA ZIP and M5 results were reused only after checking their estimation inputs against current database values. No archived raw vintage was edited and no missing housing observation was interpolated.",
        "Read this report together with final_summary_table.csv: that file contains every individual primary selection, its variables, dates, matched errors and availability. The report explains the logic and highlights exceptions rather than printing more than a thousand similar rows."
    ], [table(["Scope", "Frozen choices", "BVAR", "AR(3)", "No change"], [
        ["LA postal ZIP", zs["selected_cells"], zs["selected_estimator_counts"].get("BVAR",0), zs["selected_estimator_counts"].get("AR3",0), zs["selected_estimator_counts"].get("NAIVE",0)],
        ["Eligible CA county", cs["selected_assignments"], cs["selection_estimator_counts"].get("BVAR",0), cs["selection_estimator_counts"].get("AR3",0), cs["selection_estimator_counts"].get("NAIVE",0)]
    ], [155,105,75,75,90], "Each choice is one geography + one outcome + one horizon, not one unique geography.")],
         "zip/summary.json; county/run_summary.json; final_summary_table.csv")

    page("What was finished, and what remains open", "Task completion and limitations", [
        "The latest instructions prioritize finalizing existing evidence. Deferred work below is deliberate or blocked by an observed limitation; it is not reported as successfully completed.",
        "Assumptions retained for comparison: a fixed three-lag BVAR, prior tightness 0.20, six-month common holdback, an expanding window, and a January 2015 training floor. A later first observation moves that specification's start forward. No restart after an internal gap is allowed. The 10% M5 results remain historical material, but no new 10% or 3.5% exercise was run.",
        "Unknowns remain separate from assumptions: no one has verified this package in an installed Stata session, and the effect of future releases or revisions is not known. A static input check cannot answer either question."
    ], [table(["Requirement", "Status", "Reason / boundary"], [[a,b,d] for a,b,c,d in task_rows], [105,115,280])],
         "task_status.csv; m5/summary.json; m7/run_summary.json; native Stata status in stata/README.md")

    geo_rows = [[r.county_fips, r.county_name.replace(" County", ""), "Price, inventory, sales", "No complete rent validation" if r.geo_id in {"COUNTY_06001","COUNTY_06085"} else "Rent eligible"]
                for r in counties[counties.eligible_core].itertuples()]
    page("Which places and outcomes were actually covered?", "Geography and data eligibility", [
        f"The LA reference contains {zs['universe_zips']} postal ZIP identifiers, including county-part memberships. A ZIP touching LA County can extend beyond it; its housing index describes the whole postal ZIP. Postal ZIPs are not Census ZCTAs. The retained native ZIP targets are Zillow home values and the active smoothed, seasonally adjusted ZORI rent index.",
        f"There are {zs['price_selected_zips']} ZIPs with complete price validation and {zs['rent_selected_zips']} with complete rent validation. Having some rent observations is not enough: five fixed forecast origins require a long, uninterrupted history before each origin. The broader earlier experiment had 256 ZIPs with some ZORI data, but only 74 met the full validation comparison used here.",
        "ZIP inventory, sales, listings and unemployment are not manufactured from county values. In the ZIP systems, explicitly labeled LA County controls can help forecast a genuine ZIP price or rent target. They cannot turn a county sales number into a ZIP sales forecast.",
        "The county universe is determined by actual nonmissing live DuckDB observations, not geography registrations. Only the eight counties below have the required core price/inventory coverage. The other 50 California counties are recorded as excluded. Earlier 55-county results used raw-archive expansion and remain historical evidence, not the source for this final run.",
        "Alameda rent has a June 2020 gap. Santa Clara rent has June-August 2020 gaps. Those gaps block the frozen rental training histories; they were not filled. LA metropolitan CPI is allowed only for LA County in the county exercise."
    ], [table(["FIPS", "County", "Core targets", "Rent status"], geo_rows, [48,120,160,172])],
         "county/county_universe_and_exclusions.csv; county/input_coverage.csv; zip/all_zip_outcome_status.csv")

    model_rows = [
        ["M1", "Price + inventory; add rent in the price+rent cohort", "Basic housing system. ZIP inventory is an explicitly shared LA County control."],
        ["M2", "M1 + 30-year mortgage rate", "Tests whether borrowing-rate information adds predictive value."],
        ["M3", "M1 + unemployment rate", "The pipeline uses unemployment, not an interchangeable employment-growth measure."],
        ["M4", "Price + inventory + homes sold + new listings", "Activity system; sales are a genuine target only at county level."],
        ["M5", "Price + inventory + rate + 20%-down payment scenario", "Retained LA County experiment; matched rate-only and rate+sale-price controls."],
        ["M6", "HMDA down-payment-rate / cash alternatives", "Discontinued. No estimation or winner status in this iteration."],
        ["M7", "LA price + homes sold + rate; compare adding raw debt", "One exploratory pair only. No equity model and no final selection eligibility."],
        ["M8", "M1 + mortgage rate + unemployment + LA CPI", "Broader macro system. CPI has LA-specific geographic support and a current training gap."],
    ]
    page("What the model families mean", "A family changes the list of variables", [
        "M1, M2 and similar names are project labels, not different mathematical definitions of BVAR. A family defines which series enter the multivariate system. Within each system, every included variable is modeled using its own lagged values and the lagged values of the other variables.",
        "A price-only cohort contains price plus the stated controls; it does not require rent. A price+rent cohort adds rent and may therefore have a shorter training history. Price, inventory and sales choices use the price-only comparison; rent choices use the price+rent comparison. This avoids ranking two price models as though unequal histories were the same experiment.",
        "Exact aliases in the exports: p = zhvi; r = zori_smoothed_sa; i = active_inventory; s = homes_sold; n = new_listings; u = unemployment_rate; m = mortgage_rate_30y_monthly_average; c = cpi_u_all_items_la_nsa. ZIP shared versions ci/cs/cn/cu retain their county source geography."
    ], [table(["Family", "Inputs / definition", "Interpretation"], model_rows, [42,220,238])],
         "county/model_specifications.csv; zip/model_specifications.csv; m5/model_specifications.csv; m7/resolved_config.json")

    page("How a BVAR forecast is made", "Beginner guide: lags, transformations and shrinkage", [
        "A lag is a past observation used as an input. With three monthly lags, the model's next-month equation uses the most recent month and the two months before it. A forecast horizon is how far ahead the target is. A three-lag model can produce a three-, six-, twelve- or ten-month forecast by repeatedly forecasting one month and feeding the predicted state into the next step. Lag 3 and horizon 3 are different decisions.",
        "Housing prices, rents, inventory, sales, listings and CPI enter as 100 times the change in their natural logarithm. This is approximately a monthly percentage change for modest changes. Rates and unemployment enter in percentage-point levels. After forecasting growth, the code reconstructs a level as the origin level multiplied by exp(sum of forecast growth / 100). These are iterated posterior-mean point projections; the code does not add a lognormal mean correction.",
        "A BVAR combines the information in the observed training data with a prior. Here the prior is a Gaussian Minnesota-style prior with a fixed full OLS innovation covariance. Tightness 0.20 controls the general strength of shrinkage. Longer-lag coefficients receive tighter priors; cross-variable effects have a 0.5 relative scale adjustment using residual variability. Intercepts have a diffuse scale of ten residual standard deviations. These choices are fixed, not newly optimized in this finalization.",
        "Shrinkage does not normally delete a predictor. Coefficients are pulled toward prior means, usually zero for growth equations. For rate and unemployment level variables, the first own-lag prior mean is one. The resulting posterior balances the prior and the data. Thus the analyst chooses the prior structure, while the data influence the estimated coefficients. A coefficient near zero is not an automatic statement that the economic variable is unimportant.",
        "There is no guarantee that an important predictor will escape shrinkage. Weak or noisy samples can shrink a useful relationship. The practical check here is predictive: compare otherwise matched systems with and without the extra information, and evaluate their errors. This is why M5 has rate-only and sale-price controls, and M7 has one matched baseline.",
        "An AR(3) forecast uses only the target's own three lags. A no-change forecast simply repeats the last observed level. They are serious benchmarks: a complicated system must earn its place by improving validation performance, not by having more variables."
    ], source="src/forecasting/final_core.py; county/config.json; county/variable_dictionary.csv")

    page("How the comparison and selection work", "Validation is for choosing; later dates are for assessment", [
        "The five validation origins are December 2020, March 2021, June 2021, September 2021 and December 2021. At each origin, only the historical training segment ending at that month enters the fit. Each produces 3-, 6- and 12-month forecasts. Selection requires all five matched origins and a stable fit at every validation origin.",
        "The ten later retrospective origins run quarterly from January 2023 through April 2025. These dates were already examined earlier in the project. They can reveal whether a frozen choice continued to behave well, but they cannot honestly be renamed an untouched final test. Historical values also come from revised data, not a complete reconstruction of the releases available on each original forecast date.",
        "The preferred candidate minimizes validation RMSE, with deterministic tie rules. The county rule uses simpler model size before MAE for exact RMSE ties; the ZIP rule uses MAE and the specification identifier. AR(3) stability is calculated from its own coefficients rather than borrowing a parent BVAR flag. No-change is a constant-level forecast. No later assessment error is used to revise the frozen winner.",
        "A stability check examines whether the fitted dynamic system is explosive. Stable coefficients help avoid runaway recursive forecasts, but stability is not proof of accuracy. A stable model can still be wrong, and a model chosen on only five origins can overfit that small validation sample.",
        "For a January 2015-May 2026 training span, there are 137 monthly level observations. One observation is lost to differencing and six to the common holdback, leaving 130 response rows. January 2015-December 2020 similarly gives 72 level months and 65 response rows. The minimum is max(36, number of regressors + 12); later-starting rent histories can fail this threshold or the no-gap rule.",
        "A genuinely new final assessment needs a predeclared future evaluation window, frozen model choices and newly realized outcomes. That prospective assessment is not completed by this report."
    ], [table(["Metric", "Meaning", "How to read it"], [
        ["RMSE", "Square root of average squared error", "Lower is better; large misses count heavily."],
        ["MAE", "Average absolute forecast error", "Lower is better; remains in the target's units."],
        ["Direction accuracy", "Share predicting the correct up/down direction", "Higher is better, but does not measure error size."],
        ["Matched origins", "Same forecast dates and observed targets", "Required for a fair error comparison."],
    ], [85,190,225])], "county/selection_lock.json; zip/selection_lock.json; source configurations and forecast rows")

    zip_counts = []
    for (outcome, h), group in zchoices.groupby(["outcome", "horizon"]):
        counts = group.estimator.value_counts()
        zip_counts.append([LABELS[outcome], h, len(group), counts.get("BVAR",0), counts.get("AR3",0), counts.get("NAIVE",0)])
    zsum = summary[summary.geography_level == "postal_zip"]
    zstable = int((zsum.retrospective_n.eq(10) & zsum.retrospective_stable.eq(True)).sum())
    fallback_files = [out / "operational/summary.json"] if osummary else []
    fallback_note = "A separate operational fallback comparison is not included in the available artifacts at report-generation time. The original frozen winner remains identified even when blocked."
    fallback_content = []
    for path in fallback_files:
        value = read_json(path)
        fallback_content.append({"path": str(path.relative_to(out)), "summary": value})
    if fallback_content:
        cost = omap.loc[omap.fallback_applied, "validation_rmse_increase_pct"].median()
        fallback_note = (f"The separate operational map makes all {osummary['available_cells']} ZIP choices runnable: {osummary['original_choices_retained']} retain the original model and {osummary['fallback_cells']} use the next feasible candidate from validation ranking. It contains {osummary['operational_estimator_counts']['BVAR']} BVAR, {osummary['operational_estimator_counts']['AR3']} AR(3) and {osummary['operational_estimator_counts']['NAIVE']} no-change choices. Median fallback validation RMSE is {cost:.2f}% higher than the original winner. Later assessment results do not choose the fallback.")
    page("LA ZIP results and availability", "Historical winners are not automatically runnable today", [
        f"Across {zs['selected_cells']} ZIP outcome/horizon choices, {zs['selected_estimator_counts'].get('BVAR',0)} select BVAR, {zs['selected_estimator_counts'].get('AR3',0)} select AR(3), and {zs['selected_estimator_counts'].get('NAIVE',0)} select no-change. This is evidence against declaring one method best everywhere. The counts below distinguish price from rent and short from long horizons.",
        "Within the stable price-only BVAR candidates, M8 frequently has the lowest validation RMSE at shorter horizons; M3 becomes more competitive at twelve months. For rent, basic M1 is often the strongest BVAR candidate. These statements concern validation candidates; the final comparison still allows an AR(3) or no-change benchmark to beat them.",
        f"Of the frozen ZIP choices, {zstable} have all ten retrospective errors and stable retrospective fits. This is descriptive follow-up evidence, not independent confirmation. See each row's RMSE, MAE, direction accuracy and stability in final_summary_table.csv before interpreting a preferred family as dependable.",
        f"The original current-fit check reports {zs['current_status_counts'].get('fitted_research_only',0)} fitted choices and {zs['current_status_counts'].get('blocked_current_fit',0)} blocked choices. The major shared problem is the missing October 2025 unemployment/CPI observation. A latest observation in October 2026 does not repair a missing month inside the required training interval. Some rent series also have gaps; their exact ZIPs and reasons remain in current_failures.csv.",
        fallback_note,
        "Operational BVAR choices use M1, M2 or M4; M3/M8 remain blocked by shared gaps. Benchmarks use the target's own endpoint, usually October 2026; BVARs stop at May. Rent-join review flags remain for ZIPs 90265, 90290, 90604 and 91011; the three selected rent horizons for 90265 are flagged. Availability does not resolve that source-quality concern."
    ], [table(["Outcome", "Horizon", "Choices", "BVAR", "AR(3)", "No change"], zip_counts, [150,65,75,65,65,80])],
         "zip/selected_models.csv; zip/current_failures.csv; zip/matched_metrics.csv; final_summary_table.csv")

    la = cchoices[cchoices.geo_id == "COUNTY_06037"].sort_values(["outcome", "horizon"])
    la_rows = [[LABELS[r.outcome], r.horizon, r.family if r.estimator == "BVAR" else r.estimator,
                number(r.rmse_validation), number(r.rmse_retrospective), "Yes" if r.stable_all_retrospective else "No"] for r in la.itertuples()]
    page("County results, including the LA example", "Eight eligible counties; separate winners by target and horizon", [
        f"The county run produced {cs['selected_assignments']} frozen choices: {cs['selection_estimator_counts'].get('BVAR',0)} BVAR, {cs['selection_estimator_counts'].get('AR3',0)} AR(3), and {cs['selection_estimator_counts'].get('NAIVE',0)} no-change. Six counties have rental validation choices; all eight have price, inventory and sales choices. The full county table contains both RMSE and MAE and all ten later origins.",
        "The LA example shows why 'BVAR works better at county level' is too broad. M8 wins price validation, but its later fits are not all stable and its current fit is blocked by the October 2025 labor/CPI gap. AR(3) wins the three rent horizons. No-change wins the three inventory horizons and short-horizon sales; M4 BVAR wins twelve-month sales validation.",
        "The errors below use the target's original units: dollars for ZHVI, dollars per month for rent, and counts for inventory/sales. Do not compare a dollar RMSE directly with a sales-count RMSE. 'Later stable' means every scored retrospective system fit passed the stability check.",
        f"There are {int(cop.current_forecast_available.sum())} available standard-horizon current county projections out of {len(cop)} original choices. The remaining {int((~cop.current_forecast_available).sum())} have explicit failure records. County benchmark projections deliberately retain the matched system's May 2026 origin; unlike the ZIP benchmark option, they were not extended to a later univariate endpoint.",
        "A new county run was necessary: the legacy eight-county rent panel contained 1,116 nonmissing ZORI values; 1,115 differed from the current database and one was now missing. Prices, inventory, sales and listings reconciled over the old overlap. The old outputs were preserved, and the new run used current live inputs."
    ], [table(["LA target", "h", "Choice", "Validation RMSE", "Later RMSE", "Later stable"], la_rows, [108,25,55,110,105,97])],
         "county/selected_model_assessment.csv; county/selected_operational_status.csv; county/calculation_manifest.json")

    latest = cm[cm.geo_id == "COUNTY_06037"].set_index("alias")
    fresh_rows = [["M1/M2/M4", "County + shared-control ZIP", "May 2026", "County inventory/sales/listings endpoint"],
                  ["M3/M8", "County + shared-control ZIP", "Common endpoint May 2026; fit blocked", "October 2025 unemployment gap; CPI also missing for M8"],
                  ["M5", "Retained LA County", "May 2026", "Payment uses county sale price, whose history ends May"],
                  ["M6", "Discontinued", "Not applicable", "No forecast generated"],
                  ["M7", "Exploratory only", "Sample through May 2026", "No current production forecast; reconstructed debt input"],
                  ["ZIP AR(3)/no-change", "Native ZIP target only", "Usually October 2026", "Each target's own history; some rent endpoints/gaps differ"]]
    page("How recent is the information behind a forecast?", "Issue date, observed month and target date are different", [
        "The report's issue date is December 9, 2026. An observation date tells you the month being measured. A retrieval timestamp tells you when the file was obtained. Neither guarantees that every model input reaches the latest housing month. The model's usable endpoint is the last joint month that can support its complete training history.",
        f"In LA County, ZHVI, ZORI, unemployment and CPI have nonmissing observations through October 2026. Inventory, homes sold and new listings stop at May 2026. The last completed-month mortgage-rate average in the county input audit is {latest.loc['m','latest_nonmissing']}. A December 31, 2026 monthly-average row exists for the unfinished month; the county finalization excludes it from training and lists it in unfinished_month_exclusions.csv.",
        "To forecast March 2027 from a May 2026 data endpoint requires ten monthly steps, even though March is only three calendar months after a December issue date. From an October 2026 endpoint, March requires five steps. Asking for a March target is possible; the honest description is 'ten steps ahead from May information' or 'five steps ahead from October information,' not simply 'a three-month forecast.'",
        "A model using older inputs is not automatically useless. But its effective horizon is longer, recent shocks may be missing, and the short-horizon validation score may not describe that forecast. Dependability should be judged using comparable horizons, input ages, later errors and known gaps. No numerical confidence guarantee is inferred from freshness alone.",
        "The CSV outputs retain per-variable first/latest dates, training starts, actual origins, target dates and retrieval/source metadata. Forecasts for August or November 2026 issued in December are labeled elapsed targets. March examples reuse a model selected for a 3-, 6- or 12-month horizon at the required target distance; there was no March-specific ranking. County examples use the frozen twelve-month choice at ten steps. A model selected at three months is not thereby validated at ten months."
    ], [table(["Family / method", "Scope", "Usable endpoint", "Constraint"], fresh_rows, [95,110,130,165])],
         "county/selected_input_freshness.csv; county/input_coverage.csv; zip/variable_coverage.csv; current forecast CSVs")

    pay = mm[(mm.model_id == "M5_payment_20pct") & (mm.estimator == "BVAR")]
    pay_rows = [["Validation" if r.phase == "validation" else "Later assessed", LABELS[r.outcome], r.horizon,
                 number(r.rmse), number(r.mae), number(r.rmse_improvement_vs_rate_baseline_pct) + "%"]
                for r in pay.sort_values(["phase","outcome","horizon"]).itertuples()]
    page("M5 retained: what the payment comparison shows", "An affordability scenario, not a new observed debt measure", [
        "M5's exact payment input is mortgage_payment_20pct_down: a modeled principal-and-interest payment for a 30-year mortgage, using the county median sale price, the mortgage rate and a 20% down-payment assumption. It excludes property tax, insurance, PMI, HOA fees and maintenance. It is not a household debt-service-to-income ratio.",
        "The retained systems use the same LA training start, lags, prior and evaluation origins. The rate-only baseline contains price, inventory and mortgage rate. The underlying-price control adds median_sale_price. M5 instead adds the payment scenario. This tests whether the payment transformation adds predictive information beyond its ingredients.",
        "For price, the 20%-down model improves validation RMSE against the rate-only baseline by about 10.1%, 11.9% and 4.0% at three, six and twelve months. In the later assessment it worsens price RMSE by about 4.2%, 5.5% and 6.9%. Its later systems are not all stable. This supports retaining the experiment, not promoting it as a robust winner.",
        "Positive percentages below mean lower RMSE than the rate-only baseline; negative values mean worse performance. The rate+sale-price comparisons and direction scores remain in the detailed M5 CSVs. The inventory pattern is mixed rather than uniformly beneficial.",
        "Existing 10%-down payments are proportional to the 20%-down scenario under the same rate and price assumptions. They do not create independent monthly growth information. Historical 10% outputs are preserved; this finalization did not run another 10% or 3.5% specification."
    ], [table(["Period", "Outcome", "h", "M5 RMSE", "M5 MAE", "RMSE gain vs rate"], pay_rows, [90,110,22,90,90,98])],
         "m5/retained_metrics.csv; m5/directional_accuracy.csv; m5/summary.json; m5/input_provenance.csv")

    debt_rows = [[LABELS[r.outcome], r.horizon, r.n, number(r.baseline_rmse), number(r.debt_rmse), number(r.rmse_improvement_pct) + "%" if pd.notna(r.rmse_improvement_pct) else "Not scored"] for r in debt.itertuples()]
    page("M6 stopped; one exploratory M7 completed", "Financing extensions have explicit limits", [
        "M6 was not estimated in this iteration. The original candidate hmda_median_downpayment_rate_monthly_rt repeats an annual HMDA-based down-payment proportion across monthly rows in the available construction. A constant endogenous monthly series cannot provide varying monthly information and can cause rank or covariance problems. The proposed down_payment_20pct cash proxy merely scales sale price; its log growth is identical to sale-price growth, so it changes the interpretation rather than solving the original measurement problem.",
        "M7 compared LA ZHVI + homes sold + mortgage rate against the same system plus acs_implied_first_mortgage_balance_raw_monthly_rt. No equity model was estimated. The common data span is January 2022-May 2026. Fits stop at July or October 2025, using respectively 43 or 46 level months and 36 or 39 response rows. Both variants use the same start, lag, prior and horizon at each origin.",
        "This debt series is a modeled, benchmark-anchored PMMS scenario. It is not an independently observed monthly county mortgage balance. The 2024 ACS five-year anchor represents 2020-2024 and was reconstructed using an August 17, 2026 construction cutoff. A stored lookahead_safe flag describes that construction cutoff, not what a forecaster actually knew at a 2025 origin. This is hindsight sensitivity analysis and is excluded from final model selection.",
        f"Only {ds['successful_fits']} fits were made for this single pair. All fitted posterior systems were stable. The raw debt-growth/rate-change correlation in the common sample is about {ds['common_debt_growth_rate_change_correlation']:.3f}, so added debt information is strongly related to the rate construction. Two errors per scored cell are too few to establish general superiority.",
        "The debt augmentation worsens price RMSE at all three horizons. It improves three-month sales RMSE but worsens six-month sales RMSE. Twelve-month sales errors cannot be computed because the targets are July/October 2026 while observed sales stop in May. No missing actual was fabricated and no significance or interval claim was added."
    ], [table(["Outcome", "h", "Errors", "Baseline RMSE", "+ debt RMSE", "RMSE gain"], debt_rows, [125,25,50,105,105,90])],
         "m7/matched_comparison.csv; m7/run_summary.json; m7/debt_dependency_lineage.csv")

    static_reports = []
    for path in [out / "stata_static_contract_audit.json", out / "county/stata_contract_audit.json"]:
        if path.exists():
            static_reports.append({"file": str(path.relative_to(out)), "report": read_json(path)})
    complete_static = next((x for x in static_reports if x["file"] == "stata_static_contract_audit.json"), None)
    job_count = complete_static["report"].get("approved_jobs") if complete_static else None
    job_text = f"{job_count:,}" if isinstance(job_count, int) else "an unavailable number of"
    static_text = (f"The combined static contract audit checks {job_text} scheduled jobs and reports {'passed input-contract checks' if complete_static['report'].get('status','').startswith('static_contract_passed') else 'a failure that needs review'}." if complete_static else
                   "The county-only native input contract has passed static checks; the combined package's final audit result was not available when this report was generated.")
    qa_text = (f"Recorded project QA: pytest {qa.get('pytest',{}).get('status','not recorded')} ({qa.get('pytest',{}).get('passed','unreported')} passing tests across the documented checks); pipeline validation {qa.get('pipeline_validate',{}).get('status','not recorded')} with {qa.get('pipeline_validate',{}).get('structural_errors','unreported')} structural errors and {qa.get('pipeline_validate',{}).get('warning_checks','unreported')} warning checks; end-to-end run {qa.get('end_to_end',{}).get('status','not recorded')}. " + qa.get("pytest",{}).get("note", "") + " Consult qa_results.json and its logs. These checks do not replace Stata execution or a prospective forecast test." if qa else
               "This report does not infer a successful full test suite or pipeline validation from the existence of artifacts. Final project QA logs are the authority. If a QA result is absent from the recorded inputs, it is not silently treated as passed.")
    page("How to reproduce and review the delivery", "Code, data provisioning and honest verification status", [
        "The reproducible package uses tracked Python preparation/calculation code and native Stata 17 do-files under stata/. The Stata schedule names one estimator per job, with explicit variables, training start, origin, horizon and outcome. Benchmark jobs are univariate AR or no-change jobs. Deterministic Python point forecasts, coefficient and covariance fixtures provide references for later cross-platform checks.",
        static_text + " Static checking verifies exported schema, date coverage, job keys and reference mappings. It does not compile Mata, execute Stata, verify a Stata license or prove numerical parity. The user reported that Stata is not installed locally, so those tasks remain unverified.",
        "From the project root, prepare the package with .venv/Scripts/python.exe run_final_forecasting.py --stage all. In a licensed Stata session, run do \"C:/path/to/la_housing_database/stata/run_all.do\" \"C:/path/to/la_housing_database\". Then run .venv/Scripts/python.exe stata/reconcile_points.py. The README and stata/README.md explain geography filters, optional predictive draws and required local data provisioning. These commands are a handoff, not evidence that Stata has run.",
        "Start review with final_summary_table.csv and task_status.csv. For a specific ZIP, filter on its ZIP_ identifier and target. Check the validation and later error columns, current_status, current_reason, training_start and latest_joint_input_month. Then inspect the corresponding per-variable coverage and exact source provenance. The selected model is not a claim that the oldest input is fresh.",
        "Collaborators need the full working project and their actual writable DuckDB. Git does not transfer ignored databases, raw sources or generated outputs; provision those separately and rebuild or refresh locally. No snapshot or legacy installer is substituted. Remaining work is an independent prospective test, release-vintage reconstruction where feasible, and native Stata execution/reconciliation.",
        qa_text
    ], [table(["Artifact", "Purpose"], [
        ["final_summary_table.csv", f"All {len(summary)} primary geography/outcome/horizon selections and matched errors"],
        ["task_status.csv", "Completed, blocked and deferred requirements with reasons"],
        ["zip/ and county/", "Inputs, choices, errors, current availability, configurations and provenance"],
        ["m5/ and m7/", "Retained payment comparison and one exploratory debt comparison"],
        ["stata/; combined stata_input/", "Native code, frozen jobs and deterministic references"],
        ["report_content.json", "Readable structured report text and the exact report source inventory"],
    ], [195,305])], "README.md; stata/README.md; static contract audit artifacts; calculation manifests")

    content = dict(title="Housing Forecasting Finalization", issue_date="2026-12-09",
                   pages=pages, primary_selection_rows=len(summary), task_status=status.to_dict("records"),
                   operational_fallback_artifacts=fallback_content, static_verification=static_reports,
                   project_qa=qa,
                   source_directory=str(out.resolve()), no_untouched_test=True, stata_executed=False,
                   source_files=[str(x.relative_to(out)) for x in out.rglob("*.csv") if x.name in {
                       "selected_models.csv", "selected_model_assessment.csv", "retained_metrics.csv", "matched_comparison.csv",
                       "input_coverage.csv", "variable_coverage.csv", "selected_operational_status.csv"}])
    (out / "report_content.json").write_text(json.dumps(content, indent=2, default=str), encoding="utf-8")
    pdf_dir = root / "output/pdf"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = pdf_dir / "BVAR_Finalization_2026_12_09.pdf"
    render_report(pages, pdf_path)
    return pdf_path


def render_report(pages, path, *, as_of="2026-12-09"):
    styles = getSampleStyleSheet()
    body = ParagraphStyle("ReportBody", parent=styles["BodyText"], fontName="Helvetica", fontSize=9.3,
                          leading=12.6, spaceAfter=8, textColor=colors.HexColor("#233041"))
    title = ParagraphStyle("ReportTitle", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=20,
                           leading=23, textColor=colors.HexColor("#143451"), spaceAfter=10)
    kicker = ParagraphStyle("Kicker", parent=body, fontSize=9, leading=11, textColor=colors.HexColor("#527082"), spaceAfter=8)
    cell = ParagraphStyle("Cell", parent=body, fontSize=8.0, leading=10.6, spaceAfter=0)
    header = ParagraphStyle("HeaderCell", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    caption = ParagraphStyle("Caption", parent=body, fontSize=8, leading=10.3, textColor=colors.HexColor("#53616E"), spaceAfter=9)
    story = []
    def p(text, style=body):
        return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)
    for i, section in enumerate(pages):
        if i:
            story.append(PageBreak())
        story.extend([p(section["kicker"].upper(), kicker), p(section["title"], title)])
        for paragraph in section["paragraphs"]:
            story.append(p(paragraph))
        for item in section["tables"]:
            data = [[p(x, header) for x in item["headers"]]] + [[p(x, cell) for x in row] for row in item["rows"]]
            widths = item.get("widths") or [500/len(item["headers"])]*len(item["headers"])
            t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
            t.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#173B58")),
                                   ("VALIGN", (0,0), (-1,-1), "TOP"),
                                   ("LEFTPADDING", (0,0), (-1,-1), 6), ("RIGHTPADDING", (0,0), (-1,-1), 6),
                                   ("TOPPADDING", (0,0), (-1,-1), 5), ("BOTTOMPADDING", (0,0), (-1,-1), 5),
                                   ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.HexColor("#EFF4F7"), colors.white]),
                                   ("LINEBELOW", (0,0), (-1,0), .5, colors.HexColor("#173B58")),
                                   ("LINEBELOW", (0,1), (-1,-1), .3, colors.HexColor("#D1DCE4"))]))
            story.extend([Spacer(1,5), t, Spacer(1,7)])
            if item.get("caption"):
                story.append(p(item["caption"], caption))
        if section.get("source"):
            story.extend([Spacer(1,4), p("Evidence: " + section["source"], caption)])
    def footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#CFD9E0"))
        canvas.line(48, 42, 564, 42)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#5F6E7A"))
        canvas.drawString(48, 28, "Housing forecasting | Research finalization | " + as_of)
        canvas.drawRightString(564, 28, str(doc.page))
        canvas.restoreState()
    document = SimpleDocTemplate(str(path), pagesize=letter, rightMargin=56, leftMargin=56,
                                 topMargin=42, bottomMargin=54, title="Housing Forecasting Finalization - " + as_of,
                                 author="Housing forecasting research project")
    document.build(story, onFirstPage=footer, onLaterPages=footer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, default=Path("output/forecasting/finalization_2026_12_10"))
    args = parser.parse_args()
    print(build_report(args.root, args.output))


if __name__ == "__main__":
    main()
