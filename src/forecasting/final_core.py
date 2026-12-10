"""Audited fixed-covariance Minnesota kernel for final forecasting comparisons.

No data loading or source mutation. Calendar gaps and unidentified designs fail.
The posterior is analytic, conditional on the full OLS residual covariance.
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd
from .payment_bvar import design, iterate, spectral_radius


@dataclass
class Fit:
    beta: np.ndarray
    ols: np.ndarray
    sigma: np.ndarray
    values: np.ndarray
    base: np.ndarray
    variables: list[str]
    n: int
    q: int
    radius: float
    raw: pd.DataFrame
    lag: int = 3
    holdback: int = 6
    level_vars: frozenset = frozenset({'m', 'u', 'cu'})


def prepare(panel, variables, start, origin, *, holdback=6, lag=3,
            minimum_responses=36, level_vars=frozenset({'m','u','cu'})):
    start, origin = pd.Period(start, 'M'), pd.Period(origin, 'M')
    if start > origin:
        raise ValueError('forecast_origin_before_training_start')
    raw = panel.reindex(pd.period_range(start, origin, freq='M'))[variables]
    bad = raw.isna() | ~np.isfinite(raw)
    if bad.any().any():
        cells = [str(t)+':'+v for v in variables for t in raw.index[bad[v]]]
        raise ValueError('missing_monthly_training_cells='+'|'.join(cells[:12])+f';count={len(cells)}')
    n = len(raw)-1-holdback
    required = max(minimum_responses, 1+lag*len(variables)+12)
    if n < required:
        raise ValueError(f'insufficient_responses={n};required={required}')
    constants = [v for v in variables if raw[v].nunique() <= 1]
    if constants:
        raise ValueError('constant_endogenous_input='+'|'.join(constants))
    trans = raw.copy()
    for v in variables:
        if v not in level_vars:
            if not raw[v].gt(0).all():
                raise ValueError('nonpositive_log_input='+v)
            trans[v] = 100*np.log(raw[v]).diff()
    return trans.iloc[1:].to_numpy(float), raw


def fit(panel, variables, start, origin, *, lag=3, prior_lambda=.2,
        holdback=6, minimum_responses=36, level_vars=frozenset({'m','u','cu'})):
    if lag not in (1,3,6) or lag > holdback or prior_lambda <= 0:
        raise ValueError('invalid_lag_or_prior')
    values, raw = prepare(panel, variables, start, origin, holdback=holdback,
                          lag=lag, minimum_responses=minimum_responses, level_vars=level_vars)
    x,y = design(values, lag, holdback)
    n,q = x.shape
    k = y.shape[1]
    ols,_,rank,_ = np.linalg.lstsq(x,y,rcond=None)
    if rank < q:
        raise ValueError('rank_deficient_OLS_design')
    residual = y-x@ols
    sigma = residual.T@residual/(n-q)
    np.linalg.cholesky(sigma)
    scales = np.sqrt(np.diag(sigma))
    mean,sd = np.zeros((q,k)),np.zeros((q,k))
    sd[0] = 10*scales
    for j,v in enumerate(variables):
        if v in level_vars:
            mean[1+j,j] = 1
    for ell in range(1,lag+1):
        for j in range(k):
            for i in range(k):
                sd[1+(ell-1)*k+j,i] = prior_lambda/ell if i==j else prior_lambda*.5*scales[i]/scales[j]/ell
    invsigma = np.linalg.inv(sigma)
    prior_precision = 1/sd.reshape(-1,order='F')**2
    precision = np.kron(invsigma,x.T@x)+np.diag(prior_precision)
    information = prior_precision*mean.reshape(-1,order='F')+(x.T@y@invsigma).reshape(-1,order='F')
    chol = np.linalg.cholesky(precision)
    beta = np.linalg.solve(chol.T,np.linalg.solve(chol,information)).reshape((q,k),order='F')
    if not np.isfinite(beta).all():
        raise ValueError('nonfinite_coefficients')
    return Fit(beta,ols,sigma,values,raw.iloc[-1].to_numpy(float),list(variables),n,q,
               spectral_radius(beta,k,lag),raw,lag,holdback,frozenset(level_vars))


def paths(fitted, horizon=12):
    if horizon < 1:
        raise ValueError('horizon_must_be_positive')
    results = {'BVAR':iterate(fitted.beta,fitted.values,fitted.lag,horizon)}
    ar = []
    for j in range(len(fitted.variables)):
        x,y = design(fitted.values[:,j:j+1],3,fitted.holdback)
        b,_,rank,_ = np.linalg.lstsq(x,y,rcond=None)
        if rank < x.shape[1]:
            raise ValueError('rank_deficient_AR3_benchmark')
        ar.append(iterate(b,fitted.values[:,j:j+1],3,horizon)[:,0])
    results['AR3'] = np.column_stack(ar)
    for path in results.values():
        for j,v in enumerate(fitted.variables):
            if v not in fitted.level_vars:
                with np.errstate(over='raise',invalid='raise'):
                    path[:,j] = fitted.base[j]*np.exp(np.cumsum(path[:,j])/100)
        if not np.isfinite(path).all():
            raise ValueError('nonfinite_level_forecast')
    results['NAIVE'] = np.tile(fitted.base,(horizon,1))
    return results


def benchmark(panel, outcome, start, origin, estimator, horizon=12):
    """Univariate AR3 or no-change benchmark; does not inherit BVAR stability."""
    values,raw = prepare(panel,[outcome],start,origin)
    if estimator == 'NAIVE':
        return np.repeat(raw.iloc[-1,0],horizon), 0.0
    if estimator != 'AR3':
        raise ValueError('unknown_benchmark')
    x,y = design(values,3,6)
    b,_,rank,_ = np.linalg.lstsq(x,y,rcond=None)
    if rank < x.shape[1]:
        raise ValueError('rank_deficient_AR3_benchmark')
    path = iterate(b,values,3,horizon)[:,0]
    if outcome not in {'m','u','cu'}:
        path = raw.iloc[-1,0]*np.exp(np.cumsum(path)/100)
    return path,float(spectral_radius(b,1,3))
