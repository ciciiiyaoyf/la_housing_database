"""Build the final reader-facing DOCX from the reviewed, dated result tables.

This is presentation only. It neither refits models nor alters source data.
Run with the bundled document-authoring Python runtime.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'output/reports/final_joint_model_window_20261210'
WORK.mkdir(parents=True, exist_ok=True)
REPORT_CONFIG = json.loads((ROOT/'config/forecasting_recent_report.json').read_text(encoding='utf-8'))
DATA = ROOT / REPORT_CONFIG['evidence_directory']
OUTPUT = ROOT / REPORT_CONFIG['document']
URL = '../forecasting/recent_window_review/'
doc = Document()
sec = doc.sections[0]
sec.page_width, sec.page_height = Inches(8.5), Inches(11)
sec.top_margin = sec.bottom_margin = sec.left_margin = sec.right_margin = Inches(1)
sec.header_distance = sec.footer_distance = Inches(.45)
doc.core_properties.title = 'Housing Forecasts: Best Model and Training Window'
doc.core_properties.subject = 'Model selection, error comparisons, performance, and reader roadmap'
doc.core_properties.author = 'Los Angeles Housing Database project'
doc.core_properties.keywords = 'housing, forecasts, BVAR, RMSE, MAE, Los Angeles'

for name in ('Normal', 'Title', 'Subtitle', 'Heading 1', 'Heading 2', 'Heading 3', 'Caption', 'Header', 'Footer', 'List Bullet', 'List Number'):
    st = doc.styles[name]
    st.font.name = 'Times New Roman'
    st.font.color.rgb = RGBColor(0, 0, 0)
    rf = st.element.get_or_add_rPr().get_or_add_rFonts()
    for tag in list(rf.attrib):
        if 'Theme' in tag:
            del rf.attrib[tag]
    for tag in ('ascii', 'hAnsi', 'eastAsia', 'cs'):
        rf.set(qn('w:' + tag), 'Times New Roman')
normal = doc.styles['Normal']
normal.font.size = Pt(12)
normal.paragraph_format.line_spacing = 1.1
normal.paragraph_format.space_after = Pt(6)
normal.paragraph_format.widow_control = True
for name, size in [('Title', 18), ('Heading 1', 15), ('Heading 2', 12), ('Heading 3', 12)]:
    st = doc.styles[name]
    st.font.size = Pt(size)
    st.font.bold = True
    st.paragraph_format.space_before = Pt(12 if name != 'Title' else 0)
    st.paragraph_format.space_after = Pt(6)
    st.paragraph_format.keep_with_next = True
for border in doc.styles['Title'].element.xpath('./w:pPr/w:pBdr/w:bottom'):
    border.set(qn('w:val'), 'nil')
doc.styles['Caption'].font.size = Pt(10)
doc.styles['Caption'].font.italic = False
doc.styles['Caption'].paragraph_format.keep_with_next = True
doc.styles['Header'].font.size = doc.styles['Footer'].font.size = Pt(9)
hp = sec.header.paragraphs[0]
hp.text = 'Los Angeles Housing Database'
hp.paragraph_format.space_after = Pt(0)
fp = sec.footer.paragraphs[0]
fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
fp.add_run('December 10, 2026    ')
fld = OxmlElement('w:fldSimple'); fld.set(qn('w:instr'), 'PAGE'); fp._p.append(fld)

bookmark_id = 0
sources_used: set[str] = set()
table_evidence = []

def link(p, text, path=None, anchor=None, size=12):
    h = OxmlElement('w:hyperlink')
    if anchor:
        h.set(qn('w:anchor'), anchor)
        h.set(qn('w:history'), '1')
    else:
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        target = URL + path
        h.set(qn('r:id'), p.part.relate_to(target, RT.HYPERLINK, is_external=True))
        sources_used.add(path)
    r = OxmlElement('w:r'); pr = OxmlElement('w:rPr')
    font = OxmlElement('w:rFonts')
    font.set(qn('w:ascii'), 'Times New Roman'); font.set(qn('w:hAnsi'), 'Times New Roman')
    pr.append(font)
    sz = OxmlElement('w:sz'); sz.set(qn('w:val'), str(int(size*2))); pr.append(sz)
    color = OxmlElement('w:color'); color.set(qn('w:val'), '1F4E79'); pr.append(color)
    u = OxmlElement('w:u'); u.set(qn('w:val'), 'single'); pr.append(u)
    r.append(pr); t = OxmlElement('w:t'); t.text = text; r.append(t); h.append(r); p._p.append(h)

def para(text='', style=None, bold=False):
    p = doc.add_paragraph(style=style)
    p.add_run(text).bold = bold
    return p

def note(text):
    p = para(text)
    p.paragraph_format.line_spacing = 1.03
    p.paragraph_format.space_after = Pt(6)
    for r in p.runs: r.font.size = Pt(10)
    return p

def heading(text, anchor, newpage=True):
    global bookmark_id
    p = doc.add_heading(text, 1)
    p.paragraph_format.page_break_before = newpage
    p.paragraph_format.space_before = Pt(0)
    start = OxmlElement('w:bookmarkStart'); start.set(qn('w:id'), str(bookmark_id)); start.set(qn('w:name'), anchor)
    end = OxmlElement('w:bookmarkEnd'); end.set(qn('w:id'), str(bookmark_id))
    p._p.insert(0, start); p._p.append(end); bookmark_id += 1
    return p

def h2(text): return doc.add_heading(text, 2)

def table(headers, rows, widths=None, numeric=(), size=10.5):
    t = doc.add_table(rows=1, cols=len(headers))
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    widths = widths or [6.5/len(headers)]*len(headers)
    assert abs(sum(widths)-6.5) < .01
    for c,w in zip(t.columns, widths): c.width = Inches(w)
    props = t._tbl.tblPr
    borders = OxmlElement('w:tblBorders')
    for edge in ('top','left','bottom','right','insideH','insideV'):
        e = OxmlElement('w:'+edge); e.set(qn('w:val'),'single'); e.set(qn('w:sz'),'4'); e.set(qn('w:color'),'D9D9D9'); borders.append(e)
    props.append(borders)
    for idx, vals in enumerate([headers, *rows]):
        row = t.rows[0] if idx == 0 else t.add_row()
        trpr = row._tr.get_or_add_trPr()
        ns = OxmlElement('w:cantSplit'); trpr.append(ns)
        if idx == 0:
            repeat = OxmlElement('w:tblHeader'); trpr.append(repeat)
        for j,(cell, value, w) in enumerate(zip(row.cells, vals, widths)):
            cell.width = Inches(w); cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            cp = cell._tc.get_or_add_tcPr()
            mar = OxmlElement('w:tcMar')
            for side, amt in [('top',35),('bottom',35),('left',75),('right',75)]:
                e=OxmlElement('w:'+side); e.set(qn('w:w'),str(amt)); e.set(qn('w:type'),'dxa'); mar.append(e)
            cp.append(mar)
            if idx == 0 or idx % 2 == 0:
                sh=OxmlElement('w:shd'); sh.set(qn('w:fill'),'E7E6E6' if idx == 0 else 'F6F6F6'); cp.append(sh)
            p=cell.paragraphs[0]; p.paragraph_format.space_after=Pt(0); p.paragraph_format.space_before=Pt(0)
            p.paragraph_format.line_spacing=1.02
            p.paragraph_format.keep_with_next=idx == 0
            if j in numeric: p.alignment=WD_ALIGN_PARAGRAPH.RIGHT
            r=p.add_run(str(value)); r.font.name='Times New Roman'; r.font.size=Pt(size); r.bold=idx == 0
    spacer=para(''); spacer.paragraph_format.space_after=Pt(3)
    spacer.paragraph_format.line_spacing=Pt(2)
    spacer.runs[0].font.size=Pt(2)
    table_evidence.append({'headers':headers,'rows':rows})
    return t


def model_window(model, window):
    if model == 'NAIVE':
        return 'No change\nWindow: N/A'
    label = 'AR(3)' if model == 'AR3' else model
    return label + '\n' + {'full':'Full history', 'rolling60':'5 years', 'rolling48':'4 years'}[window]


def errors(rmse, mae, outcome):
    decimals = 2 if outcome == 'r' else 1 if outcome in {'i','s'} else 0
    return f'{rmse:,.{decimals}f} / {mae:,.{decimals}f}'


def comparison(frame, level):
    rows = []
    for outcome in ('p','r','i','s'):
        for horizon in (3,6,12):
            selected = frame.loc[frame.geo_level.eq(level) & frame.outcome.eq(outcome) & frame.horizon.eq(horizon)]
            if selected.empty:
                continue
            assert len(selected) == 1
            r = selected.iloc[0]
            target = {'p':'Value','r':'Rent','i':'Inventory','s':'Sales'}[outcome]
            rows.append([
                target + '\n' + str(horizon) + ' months',
                model_window(r.validation_selected_model, r.validation_selected_window),
                errors(r.validation_rmse, r.validation_mae, outcome),
                errors(r.selected_later_rmse, r.selected_later_mae, outcome),
                model_window(r.later_best_model, r.later_best_window),
                errors(r.later_best_rmse, r.later_best_mae, outcome),
            ])
    return table(['Target /\nhorizon', 'Validation\nchoice', 'Validation\nRMSE / MAE', 'Its later\nRMSE / MAE', 'Best later\n(retrospective)', 'Best later\nRMSE / MAE'],
                 rows, [.82,1.10,1.15,1.15,1.13,1.15], numeric=(2,3,5), size=10)


def build():
    scores_path = DATA/'joint_model_window_winners.csv'
    winners = pd.read_csv(scores_path)
    assert len(winners) == 18
    assert not winners.duplicated(['geo_level','outcome','horizon']).any()
    para('Best Model and Training Window', 'Title')
    note('Reader roadmap: county results on page 1; ZIP results, model scope and data periods on page 2. Each row identifies a model and its training window together, followed by that exact pair’s errors.')
    para('Full history wins most validation comparisons. Five years wins for three-month ZIP home values and six- and twelve-month ZIP rents. Later results often favor a different model or window, so both rankings are shown.')
    note('“Validation choice” has the lowest median validation RMSE across the same locations; MAE breaks ties. “Best later” ranks those eligible candidates by later RMSE, again using MAE for ties, and is a retrospective comparison. A single model/window is evaluated across each cohort: these errors do not blend different location-specific winners. The RMSE winner need not have the lowest MAE.')
    heading('County results', 'county', newpage=False)
    comparison(winners, 'county')
    note('Eight counties for value, inventory and sales; six for rent. Value errors are Zillow index dollars; rent errors are dollars/month; inventory and sales errors are homes. Entries are medians of location-level RMSE and MAE, not pooled errors.')
    note('Counties: Alameda, Los Angeles, Orange, Riverside, Sacramento, San Bernardino, San Diego and Santa Clara. Rent excludes Alameda and Santa Clara because their validation histories are incomplete. No change uses the latest observed level; its forecasts tie across all three windows, so its window is N/A.')
    p = note('Evidence: ')
    link(p, 'Joint model/window winners', 'joint_model_window_winners.csv', size=10)
    p.add_run('; ')
    link(p, 'all candidate comparisons', 'joint_model_window_candidates.csv', size=10)

    heading('ZIP results', 'zip')
    comparison(winners, 'zip')
    note('274 native postal ZIPs for home value; 90 for rent, using the same matched cohorts across full, five-year and four-year comparisons. ZIP inventory and sales are not forecast targets here. One common model can summarize a level without being the best model for every individual location.')
    note('Current-fit coverage: five-year AR(3) for three-month ZIP home value is stable in 269 of 274 ZIPs; ZIPs 90038, 90804, 93510, 93550 and 93551 have unstable current fits. All other reported pairs are currently usable throughout their cohorts. Current availability is reported separately from historical ranking.')
    h2('How to use the results')
    para('Use the validation choice as the selection result and the later columns to judge how it held up. Five-year M1 wins ZIP rent validation at six and twelve months, yet no change has smaller later errors. These results do not support a blanket move to recent training.')
    note('Model key: M1 is the housing core (value and inventory, with native rent in rent systems); M3 adds unemployment. AR(3) is the target-only benchmark. M2 adds mortgage rates; M4 adds sales/new listings; M8 adds rates, unemployment and CPI. M4 was compared but does not win these aggregate rows. M2/M8 lack an eligible stable validation history across the full cohort; county M8 also has LA-only scope.')
    note('All feasible families were rerun from the live DuckDB refresh. M5 financing and M7 debt are separate LA experiments and cannot fairly enter these common-cohort rankings. M6 was not estimated because its short down-payment input is constant. This report summarizes all eight families without treating unavailable fits as successful models.')
    h2('Data and evaluation periods')
    note('Source: December 10, 2026 live DuckDB run. Validation uses Jan/Apr/Jul/Oct 2022 and 2023 (eight origins). Later assessment uses Dec 2024 and Mar/Jun/Sep 2025 (four origins), with forecast outcomes through Sep 2026. These are revised-history retrospective results, not an untouched test.')
    note('Training ends at each forecast origin. Full history starts Jan 2015 or the first required observation. Five/four years use at most 60/48 monthly levels. At later origins their starts range Jan–Oct 2020 / Jan–Oct 2021. Current core fits end Oct 2026, with five/four-year starts Nov 2021 / Nov 2022, subject to actual coverage. No housing observations were filled.')
    p = note('Reproducibility: ')
    link(p, 'cohort membership', 'joint_model_window_cohorts.csv', size=10)
    p.add_run('; ')
    link(p, 'source hashes and run identity', 'review_manifest.json', size=10)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(OUTPUT)
    loaded = Document(OUTPUT)
    assert len(loaded.tables) == len(table_evidence) == 2
    for actual, expected in zip(loaded.tables, table_evidence):
        assert [[cell.text for cell in row.cells] for row in actual.rows] == [expected['headers'], *expected['rows']]
    audit = {'docx':str(OUTPUT.relative_to(ROOT)), 'sha256':hashlib.sha256(OUTPUT.read_bytes()).hexdigest(),
             'table_cells_verified':True, 'tables':2, 'rows':18,
             'source_csv_sha256':hashlib.sha256(scores_path.read_bytes()).hexdigest()}
    (WORK/'document_audit.json').write_text(json.dumps(audit, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(audit))


if __name__ == '__main__':
    build()
