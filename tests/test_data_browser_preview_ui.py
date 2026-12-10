"""Run the local browser's real preview handlers with a small DOM adapter.

The fixture supplies API responses, not a second rendering implementation. It
checks the visible state and requests after user actions without requiring a
browser installation or changing the live database.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is needed for browser interaction tests")


DOM_HARNESS = r"""
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const input = JSON.parse(readFileSync(0, 'utf8'));
const html = readFileSync(input.html, 'utf8'), elements = new Map(), requested = [], downloads = [];
class Element {
  constructor(tag, id='', attributes='') {
    this.tagName=tag.toUpperCase(); this.id=id; this.children=[]; this.listeners={};
    this.attributes={}; this.dataset={}; this.style={}; this.className=''; this._text=''; this._value='';
    this.hidden=/\bhidden\b/.test(attributes); this.disabled=/\bdisabled\b/.test(attributes);
    this.checked=/\bchecked\b/.test(attributes); this.scrollTop=0; this.scrollLeft=0;
    const field=attributes.match(/data-field="([^"]+)"/); if(field)this.dataset.field=field[1];
    this.classList={toggle:(name,on)=>{const s=new Set(this.className.split(' ').filter(Boolean));on?s.add(name):s.delete(name);this.className=[...s].join(' ');},remove:name=>this.classList.toggle(name,false)};
  }
  get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
  set textContent(value){this._text=String(value);this.children=[];}
  get text(){return this.textContent;}
  get options(){return this.children.filter(c=>c.tagName==='OPTION');}
  get value(){return this.tagName==='SELECT'?(this.options.find(c=>c.value===this._value)?.value??this.options[0]?.value??''):this._value;}
  set value(value){this._value=String(value);}
  append(...nodes){for(const node of nodes){node.parentElement=this;this.children.push(node);}}
  add(node){this.append(node);}
  replaceChildren(...nodes){this.children=[];this._text='';this.append(...nodes);}
  descendants(){return this.children.flatMap(c=>[c,...c.descendants()]);}
  setAttribute(key,value){this.attributes[key]=String(value);}
  addEventListener(type,listener){(this.listeners[type]??=[]).push(listener);}
  async dispatch(type,event={}){await Promise.all((this.listeners[type]||[]).map(fn=>fn({target:this,preventDefault(){},...event})));}
  async click(){if(this.disabled)return;if(this.tagName==='A'){downloads.push({href:this.href,filename:this.download});return;}if(this.id==='preview')return elements.get('filters').dispatch('submit');return this.dispatch('click');}
  remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(c=>c!==this);}
  focus(){document.activeElement=this;}
  scrollIntoView(){this.scrolled=true;}
  matches(selector){return selector==='input[type="checkbox"]'&&this.tagName==='INPUT'&&this.type==='checkbox';}
}
globalThis.Option=class extends Element {constructor(text,value){super('option');this.textContent=text;this.value=value;}};
for(const match of html.matchAll(/<([a-z][\w-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g))elements.set(match[3],new Element(match[1],match[3],match[2]));
const $=id=>elements.get(id);
for(const match of html.matchAll(/<select\b([^>]*\bid="([^"]+)"[^>]*)>([\s\S]*?)<\/select>/g)){
  for(const option of match[3].matchAll(/<option\b([^>]*)>([^<]*)<\/option>/g))$(match[2]).append(new Option(option[2],option[1].match(/value="([^"]*)"/)?.[1]??option[2]));
}
$('variable-picker').append($('all-variables'),$('variable-search'),$('variable-options'));
const table=new Element('table');table.append($('table-head'),$('table-body'));
const selectFilters=[...elements.values()].filter(e=>e.tagName==='SELECT'&&e.dataset.field);
globalThis.document={activeElement:null,body:new Element('body'),getElementById:$,
  createElement:tag=>new Element(tag),createTextNode:text=>{const e=new Element('#text');e.textContent=text;return e;},
  querySelectorAll:selector=>{
    if(selector==='select[data-field]')return selectFilters;
    if(selector==='button')return [...elements.values()].filter(e=>e.tagName==='BUTTON');
    const m=selector.match(/^#([\w-]+) (input|button)$/);
    if(m)return $(m[1]).descendants().filter(e=>e.tagName===m[2].toUpperCase());
    throw Error('Unsupported DOM query '+selector);
  }
};
globalThis.window={location:{search:'?dataset=nine-constructions'}};
const realTimeout=globalThis.setTimeout;
globalThis.setTimeout=(fn,ms,...args)=>{const timer=realTimeout(fn,ms,...args);if(ms===60000)timer.unref();return timer;};
const countyColumns=['date','geo_id','frequency','momentum','la_relative','source_filename','source_file_checksum_sha256','applicable_variable_ids'];
const zipColumns=['date','geo_id','frequency','pressure','postal_zip','zori_available','source_filename','source_file_checksum_sha256','applicable_variable_ids'];
const countyRows=[
  {date:'2026-11-30T00:00:00.000',geo_id:'COUNTY_06001',frequency:'monthly',momentum:null,la_relative:null,source_filename:'<source>&.csv',source_file_checksum_sha256:'a'.repeat(64),applicable_variable_ids:'momentum'},
  {date:'2026-11-30T00:00:00.000',geo_id:'COUNTY_06037',frequency:'monthly',momentum:0,la_relative:null,source_filename:'county.csv',source_file_checksum_sha256:'b'.repeat(64),applicable_variable_ids:'momentum|la_relative'}
];
const zipRows=[{date:'2026-10-31T00:00:00.000',geo_id:'ZIP_00501',frequency:'monthly',pressure:null,postal_zip:'00501',zori_available:false,source_filename:'zip/'+'nested/'.repeat(30)+'source.csv',source_file_checksum_sha256:'c'.repeat(64),applicable_variable_ids:'pressure'}];
const payload={columns:[...new Set([...countyColumns,...zipColumns])],rows:countyRows,metadata_count:3,has_more:true,notes:['Synthetic fixture; no observations added.'],
  preview_groups:[
    {row_type:'county_monthly',label:'County monthly',row_count:200,columns:countyColumns,rows:countyRows,has_more:true,
      measure_coverage:{momentum:{nonmissing_count:185,applicable_count:200,first_value_date:'2010-04-30',last_value_date:'2026-11-30'},la_relative:{nonmissing_count:22,applicable_count:25,first_value_date:'2024-01-31',last_value_date:'2026-10-31'}}},
    {row_type:'zip_monthly',label:'ZIP monthly',row_count:75,columns:zipColumns,rows:zipRows,has_more:true,
      measure_coverage:{pressure:{nonmissing_count:0,applicable_count:75,first_value_date:null,last_value_date:null}}}
  ],total_matching_rows:275,measure_columns:['momentum','la_relative','pressure'],provenance_columns:['source_filename','source_file_checksum_sha256','applicable_variable_ids']};
globalThis.fetch=async address=>{
  requested.push(address);const url=new URL(address,'http://127.0.0.1:8765');
  if(url.pathname==='/api/datasets')return new Response(JSON.stringify({datasets:[{kind:'table',dataset:'nine-constructions',label:'Nine housing constructions'}]}));
  if(url.pathname==='/api/options')return new Response(JSON.stringify({options:[]}));
  if(url.pathname==='/api/preview')return new Response(JSON.stringify(payload));
  if(url.pathname==='/api/download')return new Response('date,geo_id\n2026-11-30,COUNTY_06001\n',{headers:{'Content-Disposition':'attachment; filename="nine-constructions.csv"'}});
  throw Error('Unexpected fetch '+address);
};
const until=async predicate=>{for(let i=0;i<400;i++){if(predicate())return;await new Promise(r=>realTimeout(r,5));}throw Error('UI did not settle: '+$('error').textContent);};
vm.runInThisContext(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
await until(()=>$('preview').disabled===false);
const snapshot=()=>({
  headers:$('table-head').children[0]?.children.map(c=>c.dataset.column)??[],
  headerDetails:Object.fromEntries(($('table-head').children[0]?.children??[]).map(c=>[c.dataset.column,{text:c.textContent,title:c.title}])),
  cells:$('table-body').children.map(row=>Object.fromEntries(row.children.map((c,i)=>[$('table-head').children[0].children[i].dataset.column,{text:c.textContent,title:c.title,className:c.className,content:c.children.map(child=>({text:child.textContent,title:child.title,tabIndex:child.tabIndex}))}]))),
  caption:$('preview-caption').textContent,toolsHidden:$('preview-tools').hidden,tableHidden:$('table-wrap').hidden,
  groupControlsHidden:$('preview-group-controls').hidden,groups:$('preview-groups').children.map(b=>({text:b.textContent,pressed:b.attributes['aria-pressed'],disabled:b.disabled})),
  tableWidth:table.style.width,scrollLeft:$('table-wrap').scrollLeft,scrollTop:$('table-wrap').scrollTop,error:$('error').textContent
});
await $('preview').click();
const initial=snapshot();
await $('download').click();
$('table-wrap').scrollLeft=400;$('table-wrap').scrollTop=80;
await $('preview-groups').children[1].click();
const zip=snapshot();
$('show-provenance').checked=true;await $('show-provenance').dispatch('change');
const provenance=snapshot();
await $('download').click();
await $('preview-groups').children[0].click();
const countyProvenance=snapshot();
await $('preview-groups').children[1].click();
$('start_date').value='2026-01-01';await $('start_date').dispatch('change');
const invalidated=snapshot();
await $('preview').click();
const refreshed=snapshot();
console.log(JSON.stringify({initial,zip,provenance,countyProvenance,invalidated,refreshed,requested,downloads}));
"""


@pytest.fixture(scope="module")
def rendered_preview():
    result = subprocess.run(
        [NODE, "--input-type=module", "--eval", DOM_HARNESS],
        input=json.dumps({"html": str(ROOT / "scripts/data_browser.html")}),
        text=True, encoding="utf-8", capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_row_type_views_show_relevant_columns_and_matching_counts(rendered_preview):
    initial, postal = rendered_preview["initial"], rendered_preview["zip"]
    assert not initial["toolsHidden"] and not initial["groupControlsHidden"]
    assert "pressure" not in initial["headers"] and "postal_zip" not in initial["headers"]
    assert "Latest 2 of 200 matching rows" in initial["caption"]
    assert "275 rows across all views in CSV" in initial["caption"]
    assert "pressure" in postal["headers"] and "momentum" not in postal["headers"]
    assert "Latest 1 of 75 matching rows" in postal["caption"]
    assert [group["pressed"] for group in postal["groups"]] == ["false", "true"]
    assert not any(group["disabled"] for group in postal["groups"])
    assert postal["scrollLeft"] == postal["scrollTop"] == 0
    assert postal["cells"][0]["postal_zip"]["text"] == "00501"
    assert postal["cells"][0]["zori_available"]["text"] == "false"


def test_null_labels_use_row_applicability_and_keep_all_missing_measures(rendered_preview):
    peer, la = rendered_preview["initial"]["cells"]
    assert peer["la_relative"]["text"] == "Not applicable"
    assert peer["la_relative"]["className"] == "not-applicable"
    assert peer["momentum"]["text"] == la["la_relative"]["text"] == "Missing"
    assert la["momentum"]["text"] == "0"
    assert "pressure" in rendered_preview["zip"]["headers"]
    assert rendered_preview["zip"]["cells"][0]["pressure"]["text"] == "Missing"
    assert peer["date"]["text"] == "2026-11-30"
    assert peer["date"]["title"] == "2026-11-30T00:00:00.000"


def test_headers_show_full_filtered_coverage_even_when_preview_values_are_missing(rendered_preview):
    county, postal = rendered_preview["initial"], rendered_preview["zip"]
    assert all(row["la_relative"]["text"] in {"Missing", "Not applicable"} for row in county["cells"])
    coverage = county["headerDetails"]["la_relative"]
    assert "22 values / 25 applicable rows" in coverage["text"]
    assert "All matching rows in this view" in coverage["title"]
    assert "2024-01-31 through 2026-10-31" in coverage["title"]
    assert "185 values / 200 applicable rows" in county["headerDetails"]["momentum"]["text"]
    missing = postal["headerDetails"]["pressure"]
    assert "0 values / 75 applicable rows" in missing["text"]
    assert "No recorded values in the applicable rows matching these filters" in missing["title"]


def test_provenance_toggle_preserves_full_fields_and_download_filters(rendered_preview):
    before, after = rendered_preview["zip"], rendered_preview["provenance"]
    assert "source_file_checksum_sha256" not in before["headers"]
    assert after["cells"][0]["source_file_checksum_sha256"]["text"] == "c" * 64
    assert after["cells"][0]["applicable_variable_ids"]["text"] == "pressure"
    long_source = "zip/" + "nested/" * 30 + "source.csv"
    source_cell = after["cells"][0]["source_filename"]
    assert source_cell["text"] == source_cell["title"] == long_source
    assert source_cell["content"] == [{"text": long_source, "title": long_source, "tabIndex": 0}]
    assert rendered_preview["countyProvenance"]["cells"][0]["source_filename"]["text"] == "<source>&.csv"
    requests = [url for url in rendered_preview["requested"] if url.startswith("/api/download?")]
    assert requests == ["/api/download?kind=table&dataset=nine-constructions"] * 2
    assert [item["filename"] for item in rendered_preview["downloads"]] == ["nine-constructions.csv"] * 2


def test_filter_change_invalidates_old_views_and_next_preview_resets_group(rendered_preview):
    stale, refreshed = rendered_preview["invalidated"], rendered_preview["refreshed"]
    assert stale["toolsHidden"] and stale["tableHidden"]
    assert not refreshed["toolsHidden"] and not refreshed["tableHidden"]
    assert [group["pressed"] for group in refreshed["groups"]] == ["true", "false"]
    assert "County monthly" in refreshed["caption"]
    assert rendered_preview["requested"][-1].endswith("&start_date=2026-01-01")
    assert refreshed["error"] == ""
