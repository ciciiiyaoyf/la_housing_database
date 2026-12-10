"""Finalize the existing housing forecasting iteration; no source refresh."""
from __future__ import annotations
import os
for name in ['OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS']:
    os.environ.setdefault(name,'1')
import argparse
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage',choices=['all','zip','county','m5','m7','operational','assemble','report','package','interpolation'],default='all')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args();db=ROOT/'database/housing.duckdb'
    if args.stage=='interpolation':
        from src.forecasting.interpolation_run import run
        run(ROOT, output=args.output)
        return
    cfg=json.loads((ROOT/'config/forecasting_finalization.json').read_text())
    if args.stage=='all' and args.output is not None and cfg.get('interpolation',{}).get('enabled',False):
        raise ValueError('Custom base output is unsupported with the fixed interpolation baseline. Use the default full run, or --stage interpolation --output for a separate interpolation delivery.')
    out=(args.output or ROOT/cfg['output_directory']).resolve()
    if (cfg['lag'],cfg['prior_lambda'],cfg['common_holdback'],cfg['training_floor'])!=(3,.2,6,'2015-01'):
        raise ValueError('Frozen finalization contract changed; revise code, tests and documentation before running')
    out.mkdir(parents=True,exist_ok=True)
    (out/'resolved_config.json').write_text(json.dumps(cfg,indent=2),encoding='utf-8')
    stages=['zip','county','m5','m7','operational','assemble','report','package'] if args.stage=='all' else [args.stage]
    if args.stage=='all' and cfg.get('interpolation',{}).get('enabled',False):
        stages.append('interpolation')
    for stage in stages:
        print('START',stage,flush=True)
        if stage=='zip':
            from src.forecasting.final_zip import run_zip
            run_zip(db,out/'zip',issue_month=cfg['issue_month'],as_of=cfg['as_of'])
        elif stage=='county':
            from src.forecasting.final_county import run_county
            run_county(db,out/'county',as_of=cfg['as_of'],example_target=cfg['example_target'])
        elif stage=='m5':
            from src.forecasting.finalization import retain_m5
            from src.forecasting.payment_bvar import run_payment_experiment
            source=ROOT/cfg['m5_source_directory']
            run_payment_experiment(db,ROOT/'config/forecasting_m5_finalization.yaml',source)
            retain_m5(ROOT,out/'m5',source=source,as_of=cfg['as_of'])
        elif stage=='m7':
            from src.forecasting.final_m7 import run
            run(db,out/'m7',as_of=cfg['as_of'])
        elif stage=='operational':
            from src.forecasting.final_operational import run
            run(db,out/'zip',out/'zip/config.json',out/'operational',issue_date=cfg['as_of'],example_target=cfg['example_target'])
        elif stage=='assemble':
            from src.forecasting.finalization import assemble
            assemble(ROOT,out,as_of=cfg['as_of'])
            from stata.audit_contract import inspect_contract
            audit=inspect_contract(out/'stata_input')
            (out/'stata_static_contract_audit.json').write_text(json.dumps(audit,indent=2,default=str),encoding='utf-8')
        elif stage=='report':
            from src.forecasting.final_report import build_report
            build_report(ROOT,out,as_of=cfg['as_of'])
        elif stage=='package':
            from src.forecasting.finalization import package_delivery
            package_delivery(ROOT,out,as_of=cfg['as_of'])
        elif stage=='interpolation':
            from src.forecasting.interpolation_run import run
            settings=cfg['interpolation']
            run(ROOT, output=ROOT/settings['output_directory'], config=ROOT/settings['configuration'])
        print('DONE',stage,flush=True)

if __name__=='__main__':main()
