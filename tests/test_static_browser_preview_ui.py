"""Exercise the actual preview submit handler with deferred fetch responses.

The small DOM adapter supplies only browser primitives used by the viewer. It
loads IDs from the real HTML, runs the unmodified application module, and keeps
fetches pending to inspect what a visitor sees before the scan finishes.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is needed for viewer interaction tests")

DOM_HARNESS = r"""
import {readFileSync} from 'node:fs';
import {createHash, webcrypto} from 'node:crypto';
const input=JSON.parse(readFileSync(0,'utf8'));
const html=readFileSync(input.html,'utf8');
const elements=new Map(), scrolls=[];
class Element {
  constructor(tag,id='',attributes='') {
    this.tagName=tag.toUpperCase();this.id=id;this.children=[];this.listeners={};
    this.attributes={};this.dataset={};this._value='';this._text='';this.className='';
    this.hidden=/\bhidden\b/.test(attributes);this.disabled=/\bdisabled\b/.test(attributes);
    if(/\bdata-control\b/.test(attributes))this.dataset.control='';
    this.classList={
      toggle:(name,enabled)=>{const items=new Set(this.className.split(' ').filter(Boolean));enabled?items.add(name):items.delete(name);this.className=[...items].join(' ');},
      remove:name=>this.classList.toggle(name,false)
    };
  }
  get textContent(){return this._text;}
  set textContent(value){this._text=String(value);this.children=[];}
  get options(){return this.descendants().filter(node=>node.tagName==='OPTION');}
  get value(){return this.tagName==='SELECT'?(this.options.find(node=>node.value===this._value)?.value??this.options[0]?.value??''):this._value;}
  set value(value){this._value=String(value);}
  descendants(){return this.children.flatMap(node=>[node,...node.descendants()]);}
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this.children=[...nodes];this._text='';}
  setAttribute(key,value){this.attributes[key]=String(value);}
  removeAttribute(key){delete this.attributes[key];}
  addEventListener(type,listener){(this.listeners[type]??=[]).push(listener);}
  dispatch(type,event={}){for(const listener of this.listeners[type]||[])listener({target:this,preventDefault(){},...event});}
  click(){if(this.disabled)return;if(this.id==='preview')elements.get('filters').dispatch('submit');else this.dispatch('click');}
  focus(){document.activeElement=this;}
  scrollIntoView(options){scrolls.push({id:this.id,options});}
}
for(const match of html.matchAll(/<([a-z][\w-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g))elements.set(match[3],new Element(match[1],match[3],match[2]));
globalThis.location={origin:'https://viewer.example',search:''};
globalThis.document={
  baseURI:'https://viewer.example/',activeElement:null,
  getElementById:id=>{if(!elements.has(id))throw Error('Missing HTML element '+id);return elements.get(id);},
  createElement:tag=>new Element(tag),createElementNS:(_,tag)=>new Element(tag),
  querySelectorAll:selector=>{
    if(selector==='[data-control], #variables input')return [...elements.values()].filter(node=>'control' in node.dataset).concat(elements.get('variables').descendants().filter(node=>node.tagName==='INPUT'));
    if(selector==='#dimension-controls select')return elements.get('dimension-controls').descendants().filter(node=>node.tagName==='SELECT');
    throw Error('Unsupported DOM query '+selector);
  }
};
if(!globalThis.crypto)Object.defineProperty(globalThis,'crypto',{value:webcrypto});
const $=id=>elements.get(id), columns=['date','geo_id','measure'];
const firstRows=Array.from({length:25},(_,i)=>['2026-01-31','00123',i]);
const lastRows=Array.from({length:5},(_,i)=>['2026-02-28','00123',25+i]);
const payloads=[firstRows,lastRows].map(rows=>JSON.stringify({columns,rows}));
const dataset={id:'county-monthly',kind:'table',label:'Synthetic UI fixture',row_count:30,
  date_column:'date',geo_id_column:'geo_id',geography_type:'county',geography_options:['county'],
  place_options:[{value:'00123',geography:'county'}],context_columns:['date','geo_id'],columns,
  variables:[{variable_id:'fixture_measure',table_column:'measure',label:'Fixture measure'}],
  definitions_path:'definitions.csv',provenance_path:'provenance.csv',selectors:[],
  parts:payloads.map((payload,i)=>({path:`part-${i}.json.gz`,row_count:i===0?25:5,payload_sha256:createHash('sha256').update(payload).digest('hex')}))};
const pending=new Map(), requested=[];
globalThis.fetch=async(url,{signal}={})=>{
  const path=new URL(url).pathname.slice(1);requested.push(path);
  if(path==='manifest.json')return new Response(JSON.stringify({schema_version:2,datasets:[dataset]}));
  return new Promise((resolve,reject)=>{
    pending.set(path,{resolve,reject});
    signal?.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true});
  });
};
const until=async predicate=>{for(let tries=0;tries<600;tries++){if(predicate())return;await new Promise(resolve=>setTimeout(resolve,5));}throw Error('Timed out waiting for UI state');};
const resolvePart=index=>pending.get(`part-${index}.json.gz`).resolve(new Response(payloads[index]));
await import(input.module);
await until(()=>$('preview').disabled===false);
const snapshot=()=>({
  status:$('preview-status').textContent,caption:$('preview-caption').textContent,count:$('result-count').textContent,
  rows:$('table-body').children.length,tableHidden:$('table-wrap').hidden,empty:$('preview-empty').textContent,
  busy:$('preview-content').attributes['aria-busy'],cancelHidden:$('preview-cancel').hidden,
  previewDisabled:$('preview').disabled,focus:document.activeElement?.id,scrolls:scrolls.length,
  values:$('table-body').children.map(row=>row.children.map(cell=>cell.textContent))
});
// A stale result must disappear immediately when another preview starts.
$('table-body').append(new Element('tr'));$('table-wrap').hidden=false;$('result-count').textContent='999 stale rows';
if(input.mode==='invalid')$('select-none').click();
$('preview').click();
const immediate=snapshot();
if(input.mode==='invalid'){
  await until(()=>$('preview').disabled===false);
  console.log(JSON.stringify({immediate,final:snapshot(),requested}));
}else if(input.mode==='early-error'){
  await until(()=>pending.has('part-0.json.gz'));
  pending.get('part-0.json.gz').resolve(new Response('unavailable',{status:503}));
  await until(()=>$('preview').disabled===false);
  console.log(JSON.stringify({immediate,final:snapshot(),requested}));
}else{
  await until(()=>pending.has('part-0.json.gz'));
  resolvePart(0);
  await until(()=>pending.has('part-1.json.gz'));
  const partial=snapshot();
  if(input.mode==='cancel')$('preview-cancel').click();
  else if(input.mode==='error')pending.get('part-1.json.gz').resolve(new Response('unavailable',{status:503}));
  else resolvePart(1);
  await until(()=>$('preview').disabled===false);
  console.log(JSON.stringify({immediate,partial,final:snapshot(),requested}));
}
"""


def run_preview(mode="complete"):
    result = subprocess.run(
        [NODE, "--input-type=module", "--eval", DOM_HARNESS],
        input=json.dumps({"mode": mode, "module": (ROOT / "scripts/static_browser/app.js").as_uri(), "html": str(ROOT / "scripts/static_browser/index.html")}),
        text=True, encoding="utf-8", capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_preview_click_reveals_loading_and_rows_before_full_scan_finishes():
    result = run_preview()
    immediate, partial, final = result["immediate"], result["partial"], result["final"]
    assert immediate["focus"] == "preview-results"
    assert immediate["scrolls"] == 1
    assert immediate["rows"] == 0 and immediate["tableHidden"]
    assert immediate["count"] == "" and "Loading" in immediate["status"]
    assert immediate["busy"] == "true" and not immediate["cancelHidden"]
    assert partial["rows"] == 20 and not partial["tableHidden"]
    assert partial["count"] == "25 matching rows so far"
    assert "incomplete" in partial["caption"]
    assert partial["previewDisabled"] and partial["busy"] == "true"
    assert final["rows"] == 20 and final["count"] == "30 matching rows"
    assert final["status"] == "Preview ready: 30 matching rows."
    assert "Showing 20 of 30 rows" in final["caption"]
    assert final["busy"] == "false" and final["cancelHidden"]
    assert partial["scrolls"] == final["scrolls"] == 1
    assert final["values"][0] == ["2026-01-31", "00123", "0"]
    assert result["requested"] == ["manifest.json", "part-0.json.gz", "part-1.json.gz"]


@pytest.mark.parametrize("mode, status", [("cancel", "Preview cancelled"), ("error", "HTTP 503")])
def test_interrupted_preview_keeps_partial_rows_clearly_incomplete(mode, status):
    result = run_preview(mode)
    final = result["final"]
    assert final["rows"] == 20 and not final["tableHidden"]
    assert final["count"] == "25 matching rows so far"
    assert "incomplete" in final["caption"] and "incomplete" in final["status"]
    assert status in final["status"] and "Preview ready" not in final["status"]
    assert final["busy"] == "false" and final["cancelHidden"] and not final["previewDisabled"]
    assert final["scrolls"] == 1


def test_first_file_error_is_visible_at_focused_results_without_stale_rows():
    final = run_preview("early-error")["final"]
    assert final["rows"] == 0 and final["tableHidden"]
    assert "HTTP 503" in final["status"]
    assert "did not finish" in final["empty"]
    assert final["focus"] == "preview-results" and final["scrolls"] == 1
    assert final["busy"] == "false" and not final["previewDisabled"]


def test_invalid_selection_displays_actionable_error_at_results_without_fetching():
    result = run_preview("invalid")
    final = result["final"]
    assert "Select at least one variable" in final["status"]
    assert "could not start" in final["empty"]
    assert final["rows"] == 0 and final["tableHidden"] and final["count"] == ""
    assert final["focus"] == "preview-results" and final["scrolls"] == 1
    assert final["busy"] == "false" and not final["previewDisabled"]
    assert result["requested"] == ["manifest.json"]
