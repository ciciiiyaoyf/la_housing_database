# Source definitions and methods

This reference records source contracts, formulas, and limitations.
Coverage figures identify recorded source vintages or
verification examples; use the [data inventory](data_inventory_and_limitations.md) for
current availability and [build and refresh guide](database_build_and_refresh.md) for
general setup and validation. Raw archives and detailed licensed data remain local.

- [ACS rental availability](#acs-rental-availability)
- [AHS mortgage debt](#ahs-mortgage-debt)
- [California insurance](#california-insurance)
- [HUD USPS vacancy](#hud-usps-vacancy)
- [Construction proxies](#construction-proxies)
- [Noncontrolled rental exposure](#noncontrolled-rental-exposure)
- [Eviction estimates](#eviction-estimates)
- [Homelessness supplemental sources](#homelessness-supplemental-sources)
- [Zillow accepted history and append-only refresh](#zillow-accepted-history-and-append-only-refresh)

## Redfin county successor history

`redfin_county_monthly` uses the official public-index monthly county housing-market
and price-drop CSVs. The v2 bundle preserves both complete national files and index
bytes with member provenance. Cleaning selects the eight configured counties and
explicit NSA calendar-month rows. Active inventory is the provider's month-end
`INVENTORY`, not period-wide `ACTIVE LISTINGS`. The two percentage fields are divided
by 100 to retain the project's stored share/ratio units. Missing values are not filled.

Refresh replaces the full active history from the successor release; it does not
append revised levels to the legacy series. Fixed-reference tightness and heat use
the [frozen v2 county parameters](../metadata/comparable_county_reference_parameters_v2.json).
See the [full county contract](database_build_and_refresh.md#county-download-method-and-history-policy).

## Zillow accepted history and append-only refresh

The active county and postal-ZIP sources are `zillow_county_zhvi`,
`zillow_zip_zhvi`, `zillow_county_zori_smoothed_sa`, and
`zillow_zip_zori_smoothed_sa`. ZHVI retains the middle-tier, all-homes,
smoothed, seasonally adjusted definition. The sole active rent product is
smoothed, seasonally adjusted ZORI for all homes plus multifamily; archived NSA
rent products remain excluded. Postal ZIPs remain distinct from Census ZCTAs.

As adopted December 9, 2026, `source_history_update_policies` in
`config/pipeline.yaml` sets all four sources to `append_only`. This is a project
acceptance rule, not a claim that Zillow never revises its published history.
Each official download is retained as an immutable raw vintage. The accepted
history comes from `analytics.fact_housing_observation` in the live DuckDB,
with every observation-contract column retained, including values, nulls,
source vintage, retrieval timestamp, checksum, source filename, geography,
dates, flags, and transformation lineage.

For an existing source/variable/geography series, an incoming observation is
eligible only when its calendar date is later than that series' greatest stored
date. The endpoint includes stored null observations; it is not the last
nonmissing date. Provider corrections, newly filled historical nulls, and other
backfills at or before that endpoint are not applied. A geography newly appearing
in the source must already be approved in the live geography registry and can
contribute only dates after the greatest accepted date for the source as a whole.
It does not bring its historical raw-file observations into the accepted series.
Geographies absent from a newer download retain their earlier rows and endpoint.
No observations are interpolated or copied between county and ZIP geographies.

For example, if accepted ZIP history ends in August, a September/October file
adds those months while retaining earlier accepted values and nulls. If it omits
that ZIP entirely, the ZIP remains available through its prior endpoint. If it
adds a registered ZIP that was previously absent from the source, only dates
after the source-wide accepted endpoint are eligible. A latest file starting in
March 2000 therefore does not delete accepted January-February 2000 observations.

New rows retain the incoming vintage's provenance and the append transformation
`zillow_preserve_history_append_new_months_v1`; preserved rows keep their original
provenance. The resulting accepted series can contain different vintages at
different dates, with one observation per logical date/source/variable/geography
key. Source-history preservation is checked across all retained columns, not just
row counts. Derived general housing growth, valuation and regime inputs are
recomputed from these accepted observations, so formulas can span a boundary
between accepted vintages. They do not silently adopt a provider's revised
overlapping history. This tradeoff preserves the chosen historical values rather
than reproducing a single current provider snapshot.

A change across that vintage boundary can reflect revised provider levels as
well as economic movement. It must not automatically be interpreted as an actual
month-to-month price or rent change. For example, retained August 2026 ZIP ZORI
joined to newly appended September gives +47.93% for 90265, +26.35% for 90290,
+29.56% for 90604, and -27.97% for 91011. Comparing August and September within
the same new provider file instead gives +0.38%, +3.60%, +0.95%, and +0.33%,
respectively. These diagnostic comparisons do not overwrite accepted history;
the [current model choices](../output/forecasting/current/current_model_choices.csv)
retain the affected rent-vintage flags. Detailed local boundary evidence is
`output/refresh/zillow_append_2026_12_09/zip_rent_append_boundary_review.csv`.
Review these flags before interpreting affected growth measures or forecasts.

Cleaning requires the existing accepted database. If the database or a source's
accepted history is missing, it stops with an explicit provisioning/restoration
error. Git does not supply ignored working data. Provision or restore the
accepted working state with matching provenance before a rebuild; neither the
latest raw file nor a replay of arbitrary vintages establishes the accepted
baseline. Raw archives must never be edited to manufacture continuity.

The integrated refresh uses accepted county ZHVI facts directly for the eight
general counties in finance B/C. These facts must reconcile to the working
clean file. The statewide finance estimates also require 50 other California
counties. They start with the first eligible verified statewide archive in
the working project and append only later months for each county through the
accepted general endpoint. Their histories can differ across projects with
different archive coverage. No statewide file can fill a gap or replace an
accepted value for the eight general counties. C requires observations and
retrievals eligible by its cutoff. See the [finance guide](housing_finance_versions.md#routine-refresh)
for other inputs and coverage checks.

## ACS rental availability

### Definition and sources

```text
acs_rental_availability_rate
  = acs_for_rent_vacant_units
    / (acs_renter_occupied_units + acs_for_rent_vacant_units)
```

The Census ACS five-year Detailed Table B25004 supplies the for-rent vacant estimate
and its published 90% margin of error (`B25004_002E`, `B25004_002M`); B25003 supplies
the matched renter-occupied denominator component and margin of error
(`B25003_003E`, `B25003_003M`). The five variables are
`acs_for_rent_vacant_units`, `acs_for_rent_vacant_units_moe`,
`acs_renter_occupied_units`, `acs_renter_occupied_units_moe`, and
`acs_rental_availability_rate`.

Official references: [B25004 definitions](https://api.census.gov/data/2024/acs/acs5/groups/B25004.html),
[B25003 definitions](https://api.census.gov/data/2024/acs/acs5/groups/B25003.html),
[2024 B25004 table-based file](https://www2.census.gov/programs-surveys/acs/summary_file/2024/table-based-SF/data/5YRData/acsdt5y2024-b25004.dat),
and [ACS API availability by vintage](https://www.census.gov/data/developers/data-sets/acs-5year.2010.html).

### Geography, reliability, and frequency

Direct component estimates and margins of error are retained for Los Angeles County
and the 274 configured Census ZCTAs. The documented archives cover county vintages
2010–2024 and ZCTA vintages 2011–2024. The official 2010 ACS API does not expose ZCTA
geography; that gap is not filled. Census ZCTAs remain distinct from postal ZIPs.
The constructed rate is exposed in annual county controls.

The county rate requires both component estimates and both margins of error to be
present and nonnegative, with a positive denominator. It is suppressed if either
margin of error is greater than or equal to its estimate; a zero estimate with a
positive margin of error is unreliable. Components and their margins of error remain
available when the rate is suppressed. These native annual five-year estimates are
never interpolated, forward-filled, or expanded to monthly or quarterly observations.

Each immutable API archive preserves requested years and variables, redacted source
URLs, retrieval timestamp, Census vintage, filename, geography contract, and checksum.
The API key stays outside the repository. Refresh B25003 and B25004 together for matched vintages.

### Interpretation and missing rental inventory

This is a rental-availability proxy, not active rental-listing inventory. The separate
[HUD USPS measure](#hud-usps-vacancy) covers all residential addresses at quarterly
frequency, with different geography and reliability information; the two rates are
not combined. `rental_listing_inventory_monthly` remains unavailable because the
governing methodology identifies no approved, integrable historical listing source.
The unresolved step is source/method identification, not credentials or API activation.
A future source needs a stable listing universe, documented geography and revisions,
and usable storage terms. ZORI is a rent index, Redfin active listings are for-sale
listings, ACS is annual, and HUD USPS is all-residential; none substitutes for that stock.

## AHS mortgage debt

### Authorized scope and source context

The Four Variable Data Status Report authorizes the 2023 American Housing Survey as a
public California owner-occupied mortgage-debt calibration proxy. AHS “primary mortgage”
may not mean a legal first lien. This construction remains separate from the exact,
still-null FHFA/NMDB calibrated Version A target. Its authorization comes from that
finance-status report, not `LA_CA_Housing_Additional_Variables_Methodology.docx`.

The Census Bureau/HUD source is 2023 AHS Table Creator, Table 14A, Mortgage
Characteristics: California (`areas=00006`), owner-occupied (`filtergroup1=01`), source
ID `census_ahs_2023_ca_table14a`, native frequency `biennial_survey_year`, geography
`STATE_06`. The CSV does not embed the selected year or geography. Configuration
preserves the official query URL; cleaning requires explicit 2023/California context.
The unchanged CSV, original filename, retrieval timestamp, provider vintage, byte size,
and SHA-256 remain in the immutable archive and manifest.

### Formula and cell validation

The cleaner validates complete Table 14A section order and its exact three-column
export. It retains published estimates and margins of error for regular-mortgage
households, fourteen outstanding-principal bins, balance not reported, median principal,
and mean principal. Displayed household estimates are in thousands and are normalized
to households. Reported bins must reconcile to regular-mortgage households minus
balance-not-reported households within 0.2 thousand households, allowing independent
rounding of published cells.

```text
ahs_ca_reported_case_primary_mortgage_outstanding_principal_proxy
  = sum(14 reported-bin household estimates in published thousands)
    * 1,000 * published conditional mean principal
```

When using already-normalized household counts, the 1,000 factor is not applied again.
The archived 2023 California check records 4,585,200 regular-mortgage households,
3,381,200 reported-bin households, 1,203,800 balance-not-reported households (26.2540%),
a $418,100 conditional mean, and a $1,413,679,720,000 reported-case proxy.

### Missingness, universe, and import

The proxy excludes households with unreported balances. Applying the reported-case
mean to them would introduce an unsupported missing-at-random assumption, so no
all-household extrapolation is emitted. Published margins of error stay attached to
their original cells. No aggregate margin of error, standard error, or confidence
interval is constructed: count/conditional-mean covariance is unavailable.

The result is a 2023 statewide sensitivity, not a 2024 exact-date control, county
observation, or exact owner-occupied closed-end first-lien total. It must not be
allocated to counties or substituted into the twelve null calibrated Version A IDs.
Obtain a new official Table Creator export with margins of error enabled and import
the unchanged file:

```powershell
python run_pipeline.py --stage download --source census_ahs_2023_ca_table14a --local-file PATH_TO_OFFICIAL_CSV
```

Cleaning stops on changed headers, reordered sections, missing/suppressed/nonnumeric
required cells, duplicate keys, missing provenance, or failed bin reconciliation.

## California insurance

### Sources and annual construction

The California Department of Insurance [Residential Property Insurance Report](https://www.insurance.ca.gov/0400-news/0200-studies-reports/0250-homeowners-study/),
Part I Premium and Exposure Summary Data, supplies the official
`A-Part-I-Data-Summary.xlsx`. It is public and needs no login, API key, or subscription.
The documented coverage is exposure years 2008–2023 at California state geography.
These are neither Los Angeles County estimates nor property-specific premium quotes.

Rendered worksheets are pivot views. The cleaner reads OOXML pivot-cache definitions
and records, requires `EXP_YEAR`, `POLICY_TYPE`, `WP`, and `WE`, filters exactly to
`Homeowners Multi-Peril`, and sums all coverage ranges within each exposure year:

```text
ca_homeowners_written_premium = sum(WP)
ca_homeowners_written_exposures = sum(WE)
ca_homeowners_avg_written_premium = sum(WP) / sum(WE)
```

The annual premium amounts and average are nominal. Cleaning stops if expected
2008–2023 coverage changes, fields/values are missing, shared-item references are
invalid, record counts disagree, or annual exposures are nonpositive. Each raw
workbook remains unchanged with retrieval time, filename, byte size, and SHA-256.

The approved deflator is California DIR CPI-U All Items,
`ca_cpi_u_all_items_annual` (`1982-1984=100`). Its cleaner reads official
`EntireCCPI.PDF` and retains only rows labeled `Annual`; it never calculates annual
averages from subannual rows. The documented vintage has 71 values for 1955–2025.
This California index is distinct from Los Angeles metro CPI.

### Derived controls and frequency

- `ca_homeowners_avg_written_premium_yoy` is `premium_year / premium_previous_year - 1`
  for exact consecutive years. The documented series has 15 values for 2009–2023;
  first-year, nonconsecutive-year, missing, or nonpositive-input cases remain null.
- `ca_homeowners_avg_written_premium_monthly_control` repeats an annual exposure-year
  value at that calendar year's twelve month ends. The documented 192 rows remain
  `STATE_06`, preserve annual source observations and raw provenance, use
  `native_frequency=annual`, `final_frequency=monthly`,
  `quality_flag=carried_annual_control;mixed_frequency_control`, and
  `is_interpolated=false`. They occur in the long fact and
  `analytics.state_monthly_controls` as constructed carried-annual controls.
- `ca_homeowners_avg_written_premium_real` is
  `nominal_premium_year * California_CPI_U_2023 / California_CPI_U_year`.
  Positive premium/CPI values must match the exact year; the 2023 result equals its
  nominal value. Missing inputs stay null; no CPI interpolation or geography
  substitution is allowed. The canonical constant-2023-dollar series remains annual.

The within-year step function follows the governing document, is not release-date-aware,
and is not observed monthly data, linear interpolation, or LA County data. Any separate
analysis-layer carry of an annual value must retain an explicit carried/mixed-frequency
flag. Average premiums are non-additive ratios, not total premium flows.

### Source-specific retrieval

```powershell
python run_pipeline.py --stage download --source ca_doi_residential_property_part_i --force-download
python run_pipeline.py --stage clean --source ca_doi_residential_property_part_i
python run_pipeline.py --stage download --source ca_dir_california_cpi --force-download
python run_pipeline.py --stage clean --source ca_dir_california_cpi
```

Neither source needs credentials or a browser session. The generic XLSX downloader
handles CDI; the DIR downloader archives the official static PDF as a new immutable
vintage when its bytes change.

## HUD USPS vacancy

### Universe, variables, and licensing

Source `hud_usps_ncwm_quarterly` measures all-residential administrative addresses,
not rental advertisements, asking rents, renter tenure, or availability for rent.
It is not `rental_listing_inventory_monthly`.

```text
usps_vacant_residential_addresses
  = usps_short_term_vacant_residential_addresses
    + usps_long_term_vacant_residential_addresses
usps_residential_vacancy_rate
  = usps_vacant_residential_addresses / usps_total_residential_addresses
usps_residential_no_stat_rate
  = usps_no_stat_residential_addresses / usps_total_residential_addresses
```

The eighth variable, `usps_active_residential_addresses`, completes the identity
`total = active + vacant + no-stat`. No-stat addresses are a separate diagnostic
and never enter the vacancy numerator.

HUD USPS tract information and detailed derivatives are licensed. Raw files and
detailed county, tract, and modeled postal-ZIP-part outputs stay access-controlled
under `data/restricted/hud_usps/`, outside Git history and public CSV exports. The
required sublicense notice accompanies every copy. Configuration, methods, tests,
and nonconfidential metadata may be published.

### Official archive and geography

The verified official archive contains 75 artifacts: 73 contiguous standardized-2020
tract NCWM responses for 2008 Q1–2026 Q1 (`ncwm_standardized_2020`), one official
2026 Q1 residential tract-to-postal-ZIP crosswalk (`tract_zip_crosswalk`), and a
58-row 2020 Census California county-name/FIPS reference (`county_fips_reference_2020`).
The crosswalk vintage is fixed for all modeled ZIP histories; the county reference
resolves names without changing FIPS. The earlier derived package is superseded and
not an active input; its historical inventory/hashes remain in
`metadata/hud_usps_quarantine_manifest.csv`.

Every official artifact records role, URL/request query, filename, exact UTC retrieval
time, provider vintage/release date when supplied, geography, byte size, and SHA-256 in
`metadata/hud_usps_source_manifest.csv` and the local `metadata/raw_file_manifest.csv`.
Quarter ends are observation periods, not inferred release dates. Missing, duplicate,
malformed, or changed expected artifacts stop the rebuild.

The recorded rebuild spans 73 quarter ends and 3,029 geographies: 4,234 county-quarter
rows for all 58 California counties; 182,062 tract-quarter rows for 2,494 standardized
2020 LA County tracts; and 34,821 modeled ZIP-quarter rows for 477 LA County portions
of postal ZIPs. Across eight variables these are respectively 33,872, 1,456,496, and
278,568 observations, totaling 1,768,936.

Source tract component counts are direct provider values. County counts sum complete
constituent tract counts with null propagation; rates are computed after aggregation,
never by averaging tract percentages. `reported_value` is populated only for direct
tract components, not constructed county values, modeled ZIP values, or rates.

ZIP counts use the fixed 2026 Q1 residential-address allocation. They represent LA
County portions of postal ZIPs, not whole ZIPs or Census ZCTAs, and retain
`geography=postal_zip_county_part`, `is_modeled=true`. County sums are constructed but
not crosswalk-modeled. Row lineage retains source/crosswalk filenames, checksums,
vintages, and retrieval times.

### Frequency, validation, and source access

Native and analytical frequency stays quarterly; no monthly-panel expansion occurs.
A future monthly carry would require a separate modeled variable with
`is_interpolated=true`, never an observed monthly inventory label.

Structural failures include invalid response schemas/periods, required columns,
quarter ends, identifiers or duplicate keys; incorrect tract/county relationships,
modeled flags or ZIP scope; negative counts, invalid rate bounds or noninteger direct
counts; failed component/rate identities; and excessive crosswalk allocation loss.
Missing inputs remain missing, identities are checked only with complete inputs, and
zero-address rates stay null. In the recorded rebuild, 219 county-quarter rows are
null across dependent components/rates because constituent tracts are incomplete;
partial sums are not retained.

Plausible high rates, large changes, low denominators, and address-management
discontinuities are review warnings, not grounds for deletion, smoothing, or imputation.
Allocation residuals are reported separately against their structural threshold.
The historical 2026 Q1 LA County check was 48,211 vacant / 3,961,536 total addresses
= 0.0121697746 (1.21698%), an all-residential proxy.

`src.ingestion.hud_usps` obtains official authenticated responses and archives them
under `data/restricted/hud_usps/raw/`; `src.cleaning.hud_usps` rebuilds quarterly county,
tract, modeled ZIP-part, common-fact, and extended-lineage tables. Official references:
[dataset](https://www.huduser.gov/portal/datasets/usps.html),
[NCWM API](https://www.huduser.gov/portal/dataset/uspsncwm-api.html),
[ZIP crosswalk API](https://www.huduser.gov/portal/dataset/uspszip-api.html),
[tract sublicense](https://www.huduser.gov/portal/usps/sublicense_agreement.html), and
[California county codes](https://www2.census.gov/geo/docs/reference/codes2020/cou/st06_ca_cou2020.txt).

## Construction proxies

### Scope and completion timing

Four LA County monthly scenarios use Census Building Permits Survey
`permits_5_plus_units`: `new_apartments_completed_proxy_central`,
`new_apartments_completed_proxy_slow`,
`multifamily_under_construction_proxy_central`, and
`multifamily_under_construction_proxy_slow`. They are modeled scenarios, not observed
completions, starts, occupancy, or projects under construction. There is no unsuffixed
best estimate; cohorts remain county-specific and are never pooled across geographies.

```text
Completed[s,t] = sum(weight[s,lag] * permits_5_plus_units[t-lag])
```

| Scenario | Permit-cohort lags | Bucket share | Weight per lag |
|---|---:|---:|---:|
| Central | 12–17 months | 20% | 20% / 6 |
| Central | 18–23 months | 55% | 55% / 6 |
| Central | 24–30 months | 25% | 25% / 7 |
| Slow | 18–23 months | 20% | 20% / 6 |
| Slow | 24–29 months | 50% | 50% / 6 |
| Slow | 30–36 months | 30% | 30% / 7 |

Weights are equal within buckets, sum to one within a scenario, and are zero outside
listed lags. One permit unit therefore maps to one modeled completion over the full
horizon, subject to revisions/missingness. Central requires the complete 12–30-month
lag set and 30 months of pre-output history; Slow requires lags 18–36 and 36 months.
A missing required permit month makes that completion null, never zero or interpolated.

### Under-construction stock and lineage

```text
Stock[s,t] = Stock[s,t-1] + permits_5_plus_units[t] - Completed[s,t]
```

Opening stock is initialized from every cohort with positive uncompleted weight, not
zero. Central needs the current cohort plus ages 1–29; Slow needs current plus ages
1–35, giving complete 30-/36-month active windows. Cohort-survival initialization is
algebraically equivalent to the recurrence. A missing active-window observation makes
stock null; reinitialization occurs only after a complete window returns. Nonnegative
permits and weights must produce nonnegative completions and stocks.

Each variable has `<variable_id>_quality_flag`: populated values identify scenario,
complete history, BPS authorization input, provider imputation, and applicable pre-2022
sample-tally and/or 2022-plus full-universe regimes. Warm-up periods, absent months,
and provider-null permits carry `insufficient_required_lag_history_or_source_null`.

The four values/flags are in `analytics.county_monthly_panel` and
`analytics.renter_market_monthly`. They are not rows in
`analytics.fact_housing_observation`, which retains the native monthly permits input.
All retain BPS vintage and county identity. The January 2022 universe change remains
a comparability flag. Rebuilding a selected permit vintage rebuilds the scenarios
under `bps_5_plus_distributed_completion_lag_v1` and `bps_5_plus_stock_flow_pipeline_v1`.

## ACS five-year Detailed Tables

The 14 general ACS sources use the [Census five-year API](https://www.census.gov/data/developers/data-sets/acs-5year.html)
when `CENSUS_API_KEY` is available. Keep the key in the environment. If it
is absent or rejected, the refresh automatically retrieves official
[table-based Summary Files](https://www.census.gov/programs-surveys/acs/data/summary-file.html)
for releases ending in 2022 or later. Pre-2022 observations must already
exist in the accepted DuckDB or be obtained through the API. This method
leaves the frozen Version A finance benchmark unchanged.

For each table the fallback compares the latest accepted year with the
same release and downloads every subsequent release. It matches Los Angeles
County (FIPS `06037`) and each configured Census ZCTA separately. The API
cell `B19013_001E`, for example, corresponds to `B19013_E001` in the file.
The same mapping applies to margin-of-error cells with `M`. Every selected
estimate, margin of error and null position must agree in the overlap.
A discrepancy stops the update for that table. The fallback keeps accepted
rows with their original provenance and adds only new years.

The raw manifest identifies a fallback archive by
`retrieval_method=official_census_summary_file`. The immutable ZIP contains
the original provider files and a manifest with their source URLs, filenames,
retrieval times and SHA-256 checksums. Direct cells use
`acs_5year_api_summary_v1` or `acs_5year_table_summary_v1` according to the
input. B25127 uses `acs_b25127_vintage_normalization_v1` for both methods
because its cell definitions change over time. A new B25127 layout requires
verification before its cells can be used.

The [comparison by year and table](../output/qa/acs_summary_api_comparison_2022_2024.csv)
covers all 14 tables for the five-year releases ending in 2022, 2023 and 2024.
Across Los Angeles County and 274 Census ZCTAs, all 87,450 requested cells
matched the original API archives, including 86 missing cells. These counts
include all 44 B25127 fields requested before vintage-specific selection.
The comparison uses 106 requested fields per geography. Cleaning keeps 92.
In a separate replay starting with history through 2022, the refresh matched
25,300 cleaned cells for that release, added 50,600 cells for 2023 and 2024,
and reproduced the original 354,292 county and ZCTA observations.

For reproducibility, `scripts/verify_acs_summary.py --year YYYY --summary-dir DIR`
compares original Census DAT files with checksum-verified local API archives
and writes a per-year CSV under `output/qa/`. This optional audit requires both
sets of files. The standard refresh performs its own checks against DuckDB.

## Noncontrolled rental exposure

### Source scope and geography

The public-data construction retains 52 ACS estimate/MOE variables from
[B25032, Tenure by Units in Structure](https://api.census.gov/data/2024/acs/acs5/groups/B25032.html),
and [B25127, Tenure by Year Structure Built by Units in Structure](https://api.census.gov/data/2024/acs/acs5/groups/B25127.html),
and constructs eight annual structure/age-share variables. Source IDs are
`census_acs_5year_b25032` and `census_acs_5year_b25127`. Both use the
[ACS acquisition and verification rules](#acs-five-year-detailed-tables).

Native/final frequency is annual ACS five-year estimates: documented county vintages
2010–2024 and 274 project ZCTAs for 2011–2024, with the explicit 2010 API geography gap.
ZCTAs retain identifiers such as `ZCTA_90001` in `analytics.zcta_annual_controls`; they
are not postal ZIPs or monthly data. No interpolation, forward-fill, or monthly
expansion occurs. Archives retain vintage, retrieval time, filename, checksum, and
geography. Provider missing sentinels stay null, and estimate/90% MOE cells are separate.
The documented clean B25032/B25127 counts are 84,722/115,530 observations.

### Structure shares and vintage normalization

Let `T32 = acs_b25032_renter_total`. Same-vintage descriptive shares use B25032 renter
structure components (the numerator names below abbreviate that table's component IDs):

```text
acs_renter_occupied_1_unit_share
  = (renter_1_detached + renter_1_attached) / T32
acs_renter_occupied_2_to_4_units_share
  = (renter_2_units + renter_3_to_4_units) / T32
acs_renter_occupied_5_plus_units_share
  = (renter_5_to_9_units + renter_10_to_19_units
     + renter_20_to_49_units + renter_50_plus_units) / T32
acs_renter_occupied_mobile_other_share
  = (renter_mobile_home + renter_boat_rv_other) / T32
```

These are structure descriptions, not legal classifications. B25127 uses explicit vintage regimes and published labels:

| ACS ending vintage | Definitely-recent lower band | Cutoff-mixed band |
|---|---|---|
| 2010–2014 | Built 2000 or later | Built 1980–1999 |
| 2015–2020 | Built 2010 or later | Built 2000–2009 |
| 2021–2024 | Built 2020 or later | Built 2000–2019 |

Normalized estimates/MOEs cover total renter units and six mutually exclusive groups:
one unit, two-to-four, five-to-nineteen, twenty-to-forty-nine, fifty-plus, and mobile/other.
Let `T27 = acs_b25127_renter_total`,
`R = acs_b25127_renter_recent_lower_bound_total`, and
`M = acs_b25127_renter_cutoff_mixed_total`:

```text
acs_renter_recent_construction_share_lower_bound = R / T27
acs_renter_recent_construction_share_upper_bound = (R + M) / T27
```

The lower bound omits potentially qualifying mixed-bin units; the upper includes the whole mixed bin. Neither is an exact rolling fifteen-year share.

### Structural exposure and rent-growth sensitivities

Final exposure bounds are published only for ACS ending years 2020 onward, corresponding
to the AB 1482 effective period, not proof of legal exemption. Let `O` be total B25032
one-unit renter units, `R1` B25127 one-unit renters in the recent band, and `M1` one-unit
renters in the mixed band:

```text
noncontrolled_exposure_share_structural_proxy_lower_bound = R / T27
noncontrolled_exposure_share_structural_proxy_upper_bound
  = min(1, (R + M + O - R1 - M1) / T27)
```

Subtracting `R1 + M1` avoids double-counting. The upper proxy treats remaining one-unit
rentals as potentially exempt; ACS lacks ownership and tenant-notice conditions, so
this is a structural bound, not a legal determination. Both fields are null before
2020; required missing/invalid estimates or nonpositive denominators also yield null.

The 2024 LA County verification gives structure shares 26.9194%, 13.6184%, 58.4807%,
and 0.9815% respectively; recent construction spans 0.9888%–12.6978%; broader structural
exposure has a 37.5339% upper proxy. These diagnose formulas, not legal coverage.

Two LA County annual sensitivity fields use exact same-year December 31 matches:

```text
exposure_adjusted_noncontrolled_rent_growth_structural_proxy_lower_bound
  = December ZORI YoY growth * structural exposure lower bound
exposure_adjusted_noncontrolled_rent_growth_structural_proxy_upper_bound
  = December ZORI YoY growth * structural exposure upper bound
```

The documented 2020–2024 products are exposure-scaled aggregate sensitivities, not rent
growth within legally noncontrolled units; aggregate ZORI does not observe separate
controlled/noncontrolled segments. Negative ZORI growth reverses numerical product
order without changing the input bounds' meanings. ACS bounds are not carried to
other months, and ZCTA bounds are not joined to postal-ZIP ZORI.

### Exact-target limitations and source retrieval

`noncontrolled_exposure_share` and `exposure_adjusted_noncontrolled_rent_growth` remain
absent. A defensible point estimate needs dated state-law versions/exclusions; property
jurisdiction including incorporated/unincorporated status; every local ordinance and
amendment; construction/certificate-of-occupancy status; ownership and required notices;
affordable-housing, dormitory, mobilehome and other statutory categories; and a documented
covered-property/unit aggregation to county or ZCTA.

`config/rent_control_policy_crosswalk.csv` is an official-source-only scaffold covering
state law, City of Los Angeles RSO, and unincorporated LA County RSTPO. Every row is
`scaffold_only_not_applied`; it is incomplete across municipalities and cannot be joined
to current ACS aggregates. `COUNTY_06037` contains incorporated and unincorporated areas:
the County RSTPO must not be applied county-wide.

Scaffold references are [Civil Code 1947.12](https://leginfo.legislature.ca.gov/faces/codes_displaySection.xhtml?lawCode=CIV&sectionNum=1947.12.),
[LA City RSO](https://housing.lacity.gov/rso), and
[LA County RSTPO](https://dcba.lacounty.gov/portfolio/rent-increases/). They establish
provenance, not automated legal classifications; reverify rules by date before use.
For a separate acquisition before the standard rebuild, retrieve both inputs
with the same API or Summary File rules.

```powershell
python run_pipeline.py --stage download --source census_acs_5year_b25032 --force-download
python run_pipeline.py --stage download --source census_acs_5year_b25127 --force-download
```

Failed or incomplete responses leave earlier archives intact. Missing values
stay null within their original geography, table and vintage.

## Eviction estimates

The retained `eviction_lab_county_estimates` product is annual for 2000–2018. A periodic
source check looks for a genuine high-frequency LA County product without interpolating
the annual estimates, expanding them to months, or substituting another geography.

The authoritative discovery source is the public [Eviction Tracking System registry](https://evictionlab.org/eviction-tracking/get-the-data/).
The audit archives that page unchanged, validates the complete `ets-get-data` table,
and records every official weekly/monthly download. Availability requires a registry
row naming Los Angeles or California with a weekly or monthly Eviction Lab download.
`All Cities` and `All States` are required sentinel rows, not implicit LA County products.

The dated 2026-08-17 check of ETS Version 3.0 (page updated August 8, 2026) found no LA
or California product. No login, credentials, or paywall prevented the check. This is
a dated source finding, not a claim that the registry can never change.

- `metadata/eviction_lab_ets_source_check.csv` records audit date, page checksum/archive
  path, target matches, decision, and unchanged annual-series contract.
- `metadata/eviction_lab_ets_registry_snapshot.csv` retains the complete registry,
  official download URLs, and target-match flags.
- `data/raw/eviction_lab/ets_coverage_registry/` holds immutable official HTML snapshots.

```powershell
python -m src.ingestion.eviction_lab_ets_audit --root .
```

An incomplete/unexpected registry schema fails the audit instead of producing a false
negative. A new LA/California row yields `available_review_before_integration`; it does
not trigger ingestion until geography, definitions, coverage, and compatibility are
reviewed.

## Homelessness supplemental sources

The sources linked in `LA_Homelessness_Final_Datasets_and_Variables.docx`
supplement the existing homelessness variables. The pipeline has adapters for
the public LAHSA 2026 CoC summary and California's documented HDIS API. It retains
these three annual point-in-time (PIT) variable IDs:

- `hud_pit_overall_homeless_annual`
- `hud_pit_sheltered_homeless_annual`
- `hud_pit_unsheltered_homeless_annual`

No new analytical variable IDs are introduced. HUD's `hud_pit_coc_2007_2025`
remains the preferred source for its existing keys. Geography is native CoC or
the separately identified CA-600/CA-606/CA-607/CA-612 composite; the new LAHSA
adapter supplies only `COC_CA-600`. Service-program measures remain distinct
from the annual PIT variables.

| Supplemental source | Verified access and fit |
|---|---|
| [LAHSA 2026 LA CoC summary](https://www.lahsa.org/documents?id=10076-hc26-coc-data-summary), linked from the [release](https://www.lahsa.org/news?article=1078-2026+Greater+Los+Angeles+Homeless+Count+Data) | Public PDF with the complete All Persons row for CA-600: 68,576 total, 22,608 sheltered, and 45,968 unsheltered. The adapter maps these directly to the existing three PIT IDs. |
| [LAHSA 2026 census sub-tract workbook](https://www.lahsa.org/documents?id=10172-hc-26-raw-data-by-census-subtract-2026-08-06) | Public XLSX verified without credentials. Native LA CoC census-split tracts; no postal ZIP field. Raw counts are incomplete relative to published PIT estimates. |
| [HSH quarterly reports](https://homeless.lacounty.gov/quarterly-reports/) and [Report 32](https://homeless.lacounty.gov/quarterly-reports/quarterly-report-32/) | Public pages and downloadable report. Outreach engagement, interim enrollment, active caseload, and housing exits/placements are distinct service-system measures, not PIT stocks. |
| [DHS Housing for Health reports](https://dhs.lacounty.gov/housing-health/) | Public historical PDFs; the November 2025 report covers January–June 2025. Program outcomes have no matching existing PIT variable. The page documents HFH's January 1, 2026 move to HSH. |
| [California System Performance Measures](https://lab.data.ca.gov/dataset/ca-system-performance-measures-statewide-and-by-coc) | The public CKAN API and provider CSV were retrieved without credentials. The inspected release has 368 location/metric rows, six annual columns for 2020–2025, and eight dictionary rows. All source measures remain queryable in provider-native database tables; PIT rows also have a separate reconciliation table. |

### LAHSA's complete CoC summary and geographic limits

`lahsa_pit_coc_2026` archives the official PDF and checks its title, CoC scope,
All Persons row, nonnegative integer counts, and the identity
`total = sheltered + unsheltered`. The verified CoC PDF says data as of
April 30, 2026 and PDF created July 17, 2026. These are source dates, not count
dates. The summary identifies a single night in January 2026 without supplying
the exact night: `period_start`/`period_end` retain that month,
`source_observation_date` stays null, and December 31 is only the annual
`observation_date` index. No monthly or quarterly PIT observations are created.

The raw sub-tract workbook omits estimated dwelling occupants, estimated
unsheltered-youth counts, CalWORKs hotel/motel vouchers, and domestic-violence
shelter counts. It excludes
the Long Beach, Glendale, and Pasadena CoCs. LAHSA discourages aggregating these
tract counts to other geographic levels. A tract total therefore misses both
population components and geographic scope needed for a complete PIT measure.
It cannot fill a ZIP series: there is no postal-ZIP field, and a Census tract
or Census-split tract is neither a postal ZIP nor a ZCTA. The adapter uses the
complete CoC summary instead of summing this workbook. Missing 2026 observations
for the other three CoCs are not inferred from a county-minus-CA-600 residual,
and a 2026 four-CoC composite is not built from incomplete members.

The release also links a [county summary](https://www.lahsa.org/documents?id=10128-hc26-los-angeles-county-data-summary)
covering all four CoCs. Its title/body identify 2026, but its footer states
“Data as of 9/19/2025,” alongside a July 27, 2026 PDF creation date. Preserve this
inconsistency pending verification; do not silently assign a corrected vintage.
That issue belongs to the county PDF and does not block the independently
verified CA-600 summary, whose geography and dates are consistent. County and
sub-tract rows are not relabeled as native CoC or explicit-CoC-composite rows.

### Program activity cannot substitute for PIT stocks

[Report 32's PDF](https://file.lacounty.gov/SDSInter/lac/1192241_QR32.pdf), published
September 16, 2025, covers October–December 2024. Its exhibits note a change from
cumulative to quarterly reporting beginning FY 2024–25. A PIT stock describes
people experiencing homelessness on a single night. A program measure describes
service contact, enrollment, participation, or exit during its reporting window.
Both can be useful, but they answer different questions.

For example, QR32 page 35 reports 4,876 people newly engaged in outreach and
7,226 receiving services or referrals. The latter includes people first engaged
in an earlier period; the categories overlap and cannot be added into a homeless
population total. Page 36 reports 2,791 newly enrolled in interim housing,
8,470 active during the quarter, and 1,142 exiting to permanent housing. New
enrollment is entry into that program, not necessarily first entry into
homelessness. Active participation during a quarter is not a count on one night.
Housing exits are program outflows, not a measured fall of the same size in the
county homeless population: other entries, exits, and populations also matter.

SPA describes where participants were served in these exhibits. It does not
establish a postal-ZIP or CoC allocation, and participants can appear across
programs or teams. Preserve program scope, person/household units, reporting
window, and within-source deduplication rules before comparing figures. The
HSH/HFH program-flow measures have no equivalent configured PIT variable ID, so
they are not loaded into those annual stock variables. Public reports are
accessible; their definition and geography mismatch limits PIT harmonization,
but does not prevent source-native ingestion. Quarterly publication does not authorize PIT
interpolation or automatic quarterly observations.

### HDIS API, provider-native tables, and source selection

The adapter uses official CKAN
[package metadata](https://data.ca.gov/api/3/action/package_show?id=ca-system-performance-measures-statewide-and-by-coc),
[data records](https://data.ca.gov/api/3/action/datastore_search?resource_id=e02178d9-1d34-4798-9979-f50af9f1742e&limit=10000),
and [dictionary records](https://data.ca.gov/api/3/action/datastore_search?resource_id=fd4ff7c8-a54a-4af2-9a13-03a8fdcc9b22&limit=10000).
The v2 archive stores the three JSON responses and both original provider CSVs
in an immutable ZIP with request URLs, retrieval timestamps, checksums and
provider metadata. The adapter verifies the files against the package metadata,
matches data by location and metric and dictionary entries by column name, and
retains each matching DataStore `_id`. CSV text preserves empty fields and
literal `N/A` separately. The two sources must agree on keys and values. This
public download requires no API key. Earlier v1 JSON archives remain readable.

The August 4, 2026 release used the v1 archive format. Its package metadata
was updated August 5. The actual columns span January–December of each year
2020–2025. Quarterly publication is separate from these annual reporting
windows. There are 44 native CoCs plus California and an explicit Los Angeles
County aggregate, each with eight metrics. The 368 wide rows contain 2,116
numeric cells and 92 literal `N/A` values: M1b and PIT Count in 2021 for every
location. These missing values remain null in normalized output and remain
exact text in the provider-native table. No other nonnumeric suppression token
was observed in this release.

The October 30, 2026 release adds `April 2025 - March 2026` and its dictionary
entry. This twelve-month window overlaps calendar 2025. Retain it only in the
native table and its dictionary. It supplies no additional calendar-year PIT
observations or quarterly values. The CSV also contains empty fields in some
calendar years. Keep blanks and `N/A` as native strings and map both to null in
the two annual CoC reconciliation measures. Other tokens, missing dictionary
entries or changed reporting windows require review.

The database build materializes the following relations from the archived source
and regenerated Parquet products:

| Relation | Meaning |
|---|---|
| `raw.ca_hdis_system_performance` | All 368 original wide location/metric rows, reporting windows as text, native geographic labels, and provenance. California and Los Angeles County are retained at their actual levels. |
| `metadata.ca_hdis_system_performance_dictionary` | Eight provider column definitions in August and nine in October, each with source provenance. |
| `metadata.homelessness_source_metric_mapping` | Eight provider metrics, their existing-variable correspondence where applicable, and explicit reconciliation-only or provider-native-only status. |
| `clean.ca_hdis_system_performance` | 528 annual CoC/period/variable rows for 2020–2025. PIT Count maps to the existing overall PIT ID and M1b to the unsheltered PIT ID. The August release contained 88 nulls. No sheltered count is derived. |
| `clean.lahsa_pit_coc_2026` | Three verified January 2026 CA-600 All Persons measures under the existing PIT IDs. |
| `analytics.fact_housing_observation`, `analytics.coc_annual_controls` | Canonical annual PIT observations selected from HUD, then LAHSA only where the HUD key is absent. |

HDIS's dictionary defines M1b using the most recent calendar year in which the
CoC conducted an unsheltered count. A reporting-column year therefore does not
certify the underlying count year. The cleaner preserves that caveat and leaves
the exact count date unknown. A comparison of the August HDIS release against the
HUD clean table found all 528 HDIS keys already present, 118 nonnull HDIS
values at keys where HUD deliberately excludes incomplete counts, eight nonnull
HUD values where HDIS omits 2021, and no disagreement where both have values.
Filling those HUD nulls would conceal the incomplete-count rule and could assign
an earlier count to a later year. Both HDIS PIT metrics remain available for
reconciliation and are excluded from canonical facts, including HDIS-only keys.

Canonical selection first chooses HUD, then LAHSA for an absent HUD key;
latest vintage/retrieval is considered only within the selected provider.
Selected HUD nulls stay null. The existing `hud_pit_...` IDs describe the measures;
the row's provider/source fields identify whether HUD or LAHSA supplied it.
HDIS's remaining service measures retain their provider metric codes in the
native table without adding analytical IDs. M5's fractional text values are
preserved although the dictionary calls the measure a percentage. The August
dictionary's 2025 label mistakenly mentions 2024 while its column and description
say 2025. The original metadata is retained.

### Remaining access limits and provenance

No login or credential was required for the verified LAHSA workbook and county
summary, HSH report, HFH report, or HDIS API. Bare LAHSA PDF URLs can return a plain-text
instruction to open the Documents page; the normal public page session and
referrer enabled retrieval. Some County pages rejected a default Python HTTP
request but worked with a browser user agent. Validate response content, not
HTTP 200 alone. Earlier web-tool CSV errors and local PowerShell TLS failures
were resolved for HDIS data/dictionary by the documented API; they are not
current credential blockers. The original
[HDIS methods guide URL](https://calich.ca.gov/documents/california_system_performance_measures_guide.pdf)
still fails local certificate verification. A follow-up retrieved the official
[HCD-hosted guide](https://www.hcd.ca.gov/sites/default/files/docs/grants-and-funding/calich/performance_measure_guide.pdf)
with HTTP 200, normal TLS verification, and no authentication; all 30 pages have
extractable text. The web-reading tool still reported HTTP 403 for that same HCD
URL, so its result alone did not establish a download blocker. The successful
download's checksum, retrieval timestamp, HTTP Last-Modified (May 16, 2024),
and extraction evidence are in `output/qa/hdis_guide_access/`. This is methods
documentation; the numerical HDIS records and dictionary were already ingested
through the public API. No private CHAMP records were accessed.

Dated inspection evidence is local under
`output/qa/homelessness_supplement_*_20260930.json`, including official file URLs,
retrieval timestamps, source filenames, checksums, geography, and compatibility
findings; complete HDIS inspection payloads are under
`output/qa/homelessness_hdis_api_20260930/`. These dated inspection files do not
themselves certify ingestion. Actual downloads append
`metadata/raw_file_manifest.csv`; cleaning records its transformations and
preserves checksummed archives. HDIS wide data and dictionary intermediates are
regenerated under `data/interim/` and recreated as physical DuckDB tables on a
database build. The `homelessness` source group includes HUD, HDIS, LAHSA and the
county quarterly archive; `homelessness_supplement` selects the latter three. Run the normal
download/clean/build/validate workflow to materialize a local database and inspect
the resulting manifest and QA before treating that build as complete.

### Selected flows from county quarterly reports

`hsh_county_quarterly_reports` follows all pagination and report detail pages from
the [official archive](https://homeless.lacounty.gov/quarterly-reports/), then
downloads every published PDF link. Exact HTML/PDF bytes and the discovery
inventory are immutable under `data/raw/hsh_quarterly_reports/`, with filenames,
retrieval timestamps, original URLs, SHA-256 checksums and publication dates when
unambiguous. An incomplete discovery/download run fails and retains a retryable
inventory under `output/qa/hsh_quarterly_reports/`. An obsolete cover-image PDF
link returning 404/410 may remain a recorded warning when the same page's
working official full report is independently verified for that report number.
Other failures remain blocking. Publication dates never become
observation dates.

The active selection follows the supplemental document's three flow families:
newly engaged unsheltered people, interim-housing entries/enrollment, and
permanent-housing exits/placements. Exact metric rows or columns are selected;
matching a topic somewhere on a page does not admit its other numbers. Active
caseloads, services/referrals, percentages, targets and unrelated report content
are excluded. Original metric labels, program, geography, people/household units,
reporting-period labels, reported tokens and source-cell provenance are retained.
Dates are populated only from an explicit supported source period; unresolved
dates stay null. Fiscal-year and cumulative totals are never split into quarters.

`data/interim/hsh_quarterly_reports/selected_flows.parquet` becomes the physical
`raw.hsh_quarterly_flows` table. `raw.hsh_quarterly_reports` is a minimal source
provenance index with selected-flow counts. The field dictionary is saved in
`metadata/hsh_quarterly_report_dictionary.csv` and
`metadata.hsh_quarterly_report_dictionary`; the transformation log records the
selection. Full PDF text, generic table cells, OCR payloads and the former broad
QR32 sample are not active database tables. The parser cache retains internal
extraction evidence. Raw archived PDFs are immutable.

`selected_flow_qa.json` records coverage of all numbered report groups and gaps
for each selected category. An archived PDF does not guarantee recoverable
observations. `report_number` identifies a listing page, which may cross-link
another report; source checksums distinguish documents. Source programs and
periods can overlap, so rows must not be blindly summed. These flows are not PIT
stocks and create no analytical variable IDs or canonical fact observations.
Structural QA checks selection scope, numeric source tokens, provenance,
dictionary coverage, database equality and absence of retired broad tables.

In the archive inspected on October 1, 2026, Reports 1–2 describe implementation
and targets without the selected realized outcomes. Reports 3–8 require narrowly
matched narrative passages for some placement counts. Earlier outreach tables
in Reports 7–10 say "engaged" without identifying newly engaged people, so those
figures cannot fill the newly-engaged category. Missing source markers and
ambiguous numeric text remain explicit. These are source-content and definition
limits, not credential or PDF-download failures.

## December 2026 source-format compatibility

The December 9 refresh adds three narrowly scoped provider-format adapters.
Redfin ZIP accepts an exact 87-column `official_all_metrics_nsa_v4` contract and
requires every row to declare seasonal adjustment `false`. Existing metric
mappings and the versioned LA postal ZIP filter are retained; added measures
remain raw-only. California FHFA purchase-only HPI accepts exact `indx_nsa` /
`indx_sa` aliases while rejecting ambiguous or missing columns. IRS migration
CSV decoding accepts UTF-8 with a byte-order mark and falls back to Latin-1 for
legacy files. Raw archives are unchanged. Configuration, variable notes and
transformation logs describe these adapters; focused tests protect all three.
The source refresh audit and before/after coverage are in
`output/refresh/2026_12_09/`. A format adapter does not waive source coverage
checks. The subsequent county successor migration resolves the prior hold through
full-history replacement and separately frozen normalization v2.
