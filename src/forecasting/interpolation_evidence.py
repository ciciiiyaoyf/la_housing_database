"""Assemble interpolation comparison CSVs without document generation."""
from pathlib import Path

import pandas as pd


def export_summary(root, out):
    """Combine county/ZIP choices, forecasts and paired post-gap metrics."""
    out = Path(out)
    county = pd.read_csv(out/'county/operational_selected_models.csv')
    zips = pd.read_csv(out/'zip/operational_selected_models.csv')
    cp = pd.read_csv(out/'county/current_forecasts.csv')
    zp = pd.read_csv(out/'zip/current_forecasts.csv')
    cm = pd.read_csv(out/'county/postgap_matched_metrics.csv')
    zm = pd.read_csv(out/'zip/postgap_matched_metrics.csv')
    choices = pd.concat([county, zips.rename(columns={'original_source_spec_id':'original_spec_id'})], ignore_index=True)
    choices.to_csv(out/'current_model_choices.csv', index=False)
    forecasts = pd.concat([cp, zp], ignore_index=True)
    forecasts.to_csv(out/'current_forecasts.csv', index=False)
    march = forecasts[forecasts.target_month.eq('2027-03')]
    march.to_csv(out/'march_2027_forecasts.csv', index=False)
    paired = pd.concat([
        cm.assign(geography_level='county').rename(columns={'n':'paired_origins', 'original_rmse':'imputed_rmse',
            'original_gain_vs_fallback_pct':'rmse_gain_pct'}),
        zm.assign(geography_level='postal_zip')], ignore_index=True)
    paired.to_csv(out/'postgap_comparison_by_location.csv', index=False)
    return choices, forecasts, paired
