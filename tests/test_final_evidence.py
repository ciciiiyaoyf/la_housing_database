"""Paired accuracy exports must not select BVARs using later outcomes."""
import pandas as pd

from src.forecasting.final_evidence import matched_bvar_comparisons


def metrics():
    rows=[]
    for spec,val,later in [('county_M1_price_only',10,30),('county_M2_price_only',15,1)]:
        for phase,n,origins,b in [('validation',5,'2020-12|2021-03|2021-06|2021-09|2021-12',val),
                                  ('retrospective',10,'2023-01|2023-04|2023-07|2023-10|2024-01|2024-04|2024-07|2024-10|2025-01|2025-04',later)]:
            for estimator,rmse in [('BVAR',b),('AR3',20),('NAIVE',25)]:
                rows.append(dict(geo_id='COUNTY_06037',outcome='p',horizon=3,spec_id=spec,
                    estimator=estimator,phase=phase,n=n,origins=origins,train_start='2015-01',
                    stable_all=True,cohort='price_only',rmse=rmse,mae=rmse/2))
    return pd.DataFrame(rows)


def test_best_bvar_is_chosen_on_validation_even_when_another_wins_later():
    result=matched_bvar_comparisons(metrics(),'county')
    assert set(result.spec_id)=={'county_M1_price_only'}
    assert result.set_index('phase').loc['validation','bvar_beats_both']
    assert not result.set_index('phase').loc['retrospective','bvar_beats_both']


def test_unmatched_later_origins_are_not_reported_as_comparable():
    frame=metrics()
    frame.loc[(frame.estimator=='AR3')&(frame.phase=='retrospective'),'origins']='different'
    assert set(matched_bvar_comparisons(frame,'county').phase)=={'validation'}


def test_invalid_validation_origins_and_unstable_validation_are_not_candidates():
    frame=metrics()
    frame.loc[(frame.spec_id=='county_M1_price_only')&(frame.phase=='validation'),'stable_all']=False
    frame.loc[(frame.spec_id=='county_M2_price_only')&(frame.phase=='validation'),'origins']='wrong'
    assert matched_bvar_comparisons(frame,'county').empty


def test_zip_compares_selected_family_with_once_exported_matched_m1_benchmarks():
    frame=metrics().drop(columns='cohort')
    frame['spec_id']=frame.spec_id.replace({'county_M1_price_only':'M1_shared_county_price_only',
                                          'county_M2_price_only':'M2_shared_county_price_only'})
    frame=frame[(frame.estimator=='BVAR') | frame.spec_id.eq('M1_shared_county_price_only')].copy()
    frame.loc[(frame.spec_id=='M2_shared_county_price_only') & (frame.phase=='validation'),'rmse']=1
    result=matched_bvar_comparisons(frame,'postal_zip')
    assert len(result)==2
    assert set(result.spec_id)=={'M2_shared_county_price_only'}
    assert result.bvar_beats_both.all()
