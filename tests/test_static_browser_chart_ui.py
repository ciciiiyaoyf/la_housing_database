"""Chart selection regressions with explicitly synthetic coverage and observations."""
from __future__ import annotations

import json
import subprocess

import pytest

from test_static_browser_preview_ui import DOM_HARNESS, NODE, ROOT

pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is needed for viewer interaction tests")

# Reuse the small browser-primitives adapter, then supply chart-specific records.
CHART_HARNESS = DOM_HARNESS.partition("const $=id=>elements.get(id), columns=")[0] + r"""
const $=id=>elements.get(id),columns=['date','geo_id','geography_type','row_type','applicable_variable_ids','unemployment','pressure','relative','share','transition','regime_id','from_regime_id','to_regime_id'];
const rows=[
 ['2026-01-31','COUNTY_06037','county','county_monthly','unemployment|relative',4.5,null,1,null,null,null,null,null],
 ['2026-02-28','COUNTY_06037','county','county_monthly','unemployment|relative',4.6,null,2,null,null,null,null,null],
 ['2026-01-31','ZIP_00005','postal_zip','zip_monthly','pressure',null,0,null,null,null,null,null,null],
 ['2020-12-31','COUNTY_06037','county','zip_regime_transition_quarterly','transition',null,null,null,null,10,null,'0','1'],
 ['2020-12-31','COUNTY_06037','county','zip_regime_transition_quarterly','transition',null,null,null,null,20,null,'0','2'],
 ['2020-12-31','COUNTY_06037','county','zip_regime_transition_quarterly','transition',null,null,null,null,30,null,'1','0']
];
const group=(variable_id,place,geography,row_type,selectors={},numeric_count=2)=>({variable_id,place,geography,row_type,selectors,numeric_count,row_count:2,min_date:'2026-01-31',max_date:'2026-02-28'});
const dataset={id:'nine-constructions',kind:'table',label:'Synthetic chart fixture',row_count:rows.length,
 date_column:'date',geo_id_column:'geo_id',geography_column:'geography_type',geography_type:'mixed',geography_options:['county','postal_zip'],
 place_options:[{value:'COUNTY_06037',label:'Fixture county',geography:'county'},{value:'COUNTY_06001',geography:'county'},{value:'ZIP_00005',geography:'postal_zip'},{value:'ZIP_00006',geography:'postal_zip'}],
 context_columns:columns.filter(c=>!['unemployment','pressure','relative','share','transition'].includes(c)),columns,
 variables:['unemployment','pressure','relative','share','transition'].map(variable_id=>({variable_id,table_column:variable_id,label:variable_id,geographies:variable_id==='pressure'?['postal_zip']:['county']})),
 definitions_path:'definitions.csv',provenance_path:'provenance.csv',
 selectors:[{column:'row_type',values:['county_monthly','zip_monthly','zip_regime_transition_quarterly','zip_regime_summary_quarterly']}],
 chart_series:[group('unemployment','COUNTY_06037','county','county_monthly'),group('unemployment','COUNTY_06001','county','county_monthly'),
 group('pressure','ZIP_00005','postal_zip','zip_monthly'),group('pressure','ZIP_00006','postal_zip','zip_monthly',{},0),
 group('relative','COUNTY_06037','county','county_monthly'),
 group('share','COUNTY_06037','county','zip_regime_summary_quarterly',{regime_id:'0'}),group('share','COUNTY_06037','county','zip_regime_summary_quarterly',{regime_id:'1'}),
 ...[{from_regime_id:'0',to_regime_id:'1'},{from_regime_id:'0',to_regime_id:'2'},{from_regime_id:'1',to_regime_id:'0'}].map(selectors=>({...group('transition','COUNTY_06037','county','zip_regime_transition_quarterly',selectors,1),min_date:'2020-12-31',max_date:'2020-12-31'}))],parts:[]};
const payload=JSON.stringify({columns,rows});dataset.parts=[{path:'data.json.gz',row_count:rows.length,payload_sha256:createHash('sha256').update(payload).digest('hex')}];
const requested=[];let finish;
globalThis.fetch=async(url,{signal}={})=>{
 const path=new URL(url).pathname.slice(1);requested.push(path);
 if(path==='manifest.json')return new Response(JSON.stringify({schema_version:2,datasets:[dataset]}));
 return new Promise((resolve,reject)=>{finish=()=>resolve(new Response(payload));signal?.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true});});
};
const until=async predicate=>{for(let n=0;n<600;n++){if(predicate())return;await new Promise(resolve=>setTimeout(resolve,5));}throw Error('UI did not settle');};
const ui=await import(input.module);
await until(()=>$('preview').disabled===false);
const choose=(id,value)=>{$(id).value=value;$(id).dispatch('change');};
const options=id=>$(id).options.map(option=>option.value).filter(Boolean);
const state=()=>({measure:$('chart-variable').value,place:$('chart-place').value,places:options('chart-place'),rowType:$('chart-row-type').value,rowTypes:options('chart-row-type'),
 from:options('chart-from_regime_id'),to:options('chart-to_regime_id'),regimes:options('chart-regime_id'),ready:!$('draw-chart').disabled,availability:$('chart-availability').textContent,status:$('chart-status').textContent,caption:$('chart-caption').textContent,
 circles:$('chart').descendants().filter(node=>node.tagName==='CIRCLE').length});
let result;
if(input.mode==='compatibility'){
 choose('chart-variable','pressure');choose('chart-place','ZIP_00005');const zip=state();
 choose('chart-variable','unemployment');const county=state();
 choose('chart-place','COUNTY_06001');choose('chart-variable','relative');
 result={zip,county,relative:state()};
}else if(input.mode==='dimensions'){
 choose('chart-variable','share');choose('chart-place','COUNTY_06037');const summary=state();
 choose('chart-regime_id','0');const readySummary=state();
 choose('chart-variable','transition');const transition=state();
 choose('chart-from_regime_id','0');const fromZero=state();choose('chart-to_regime_id','2');const pair=state();
 choose('chart-from_regime_id','1');result={summary,readySummary,transition,fromZero,pair,changedFrom:state()};
}else{
 choose('chart-variable',input.mode==='single'?'transition':'unemployment');choose('chart-place','COUNTY_06037');
 if(input.mode==='single'){choose('chart-from_regime_id','0');choose('chart-to_regime_id','2');}
 // Chart choices must work independently of incompatible/empty table selections.
 choose('geography','postal_zip');$('select-none').click();
 $('draw-chart').click();await until(()=>Boolean(finish));const pending=state();
 if(input.mode==='cancel')$('chart-cancel').click();else finish();
 await until(()=>$('preview').disabled===false);
 result={pending,final:state(),requested,tableGeography:$('geography').value};
}
console.log(JSON.stringify(result));
"""


def run_chart(mode):
    result = subprocess.run(
        [NODE, "--input-type=module", "--eval", CHART_HARNESS],
        input=json.dumps({"mode": mode, "module": (ROOT / "scripts/static_browser/app.js").as_uri(), "html": str(ROOT / "scripts/static_browser/index.html")}),
        text=True, encoding="utf-8", capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_measure_filters_places_and_row_types_without_substituting_geographies():
    result = run_chart("compatibility")
    assert result["zip"]["places"] == ["ZIP_00005"]  # All-null ZIP is unavailable.
    assert result["zip"]["rowTypes"] == ["zip_monthly"]
    assert result["zip"]["ready"]
    county = result["county"]
    assert county["places"] == ["COUNTY_06001", "COUNTY_06037"]
    assert county["rowTypes"] == ["county_monthly"]
    assert county["place"] == "" and not county["ready"]
    assert "ZIP_00005 has no numeric observations" in county["availability"]
    assert result["relative"]["places"] == ["COUNTY_06037"]
    assert result["relative"]["place"] == ""  # Do not silently replace the chosen county.


def test_summary_and_transition_keys_select_one_actual_series():
    result = run_chart("dimensions")
    assert result["summary"]["regimes"] == ["0", "1"] and not result["summary"]["ready"]
    assert result["readySummary"]["ready"]
    assert result["transition"]["from"] == ["0", "1"] and result["transition"]["to"] == []
    assert result["fromZero"]["to"] == ["1", "2"]
    assert result["pair"]["ready"]
    assert result["changedFrom"]["to"] == ["0"] and result["changedFrom"]["ready"]
    assert "Only one numeric observation" in result["pair"]["availability"]


def test_chart_uses_own_measure_and_geography_even_with_empty_table_selection():
    result = run_chart("draw")
    assert result["tableGeography"] == "postal_zip"
    assert "Loading" in result["pending"]["status"]
    assert result["final"]["circles"] == 2
    assert "Chart ready" in result["final"]["status"]
    assert result["requested"] == ["manifest.json", "data.json.gz"]


def test_one_observation_transition_draws_one_point_and_explains_no_trend():
    final = run_chart("single")["final"]
    assert final["circles"] == 1
    assert "Only one numeric observation" in final["caption"]
    assert "no trend" in final["caption"]


def test_chart_cancel_feedback_stays_at_the_chart_and_restores_controls():
    final = run_chart("cancel")["final"]
    assert "Chart loading cancelled" in final["status"]
    assert final["circles"] == 0 and final["ready"]
