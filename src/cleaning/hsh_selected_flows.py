"""Select requested HSH program flows without creating analytical variables.

The full PDF transcription is a working cache, not this module's output. Only
recognized metric rows/columns are retained. Historical periods and program
populations overlap; selected rows are source observations, never a summed or
quarterized time series.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

import pandas as pd

from src.cleaning.hsh_reports import BBOX_COLUMNS, CELL_KEY, PROVENANCE_COLUMNS, SOURCE_ID

TABLE_NAME = "raw.hsh_quarterly_flows"
TRANSFORMATION_ID = "hsh_selected_program_flows_v1"
CATEGORIES = ("newly_engaged_unsheltered", "interim_housing_entries", "permanent_housing_exits_placements")
OUTPUT_COLUMNS = PROVENANCE_COLUMNS + CELL_KEY[1:] + [
    "selection_index", "evidence_kind", "source_text_start", "source_text_end", "source_evidence_text",
    "selection_category", "program_label", "geography_label", "geography_basis",
    "source_metric_label", "reported_value", "value", "value_basis", "unit",
    "period_label", "period_start", "period_end", "period_basis",
    "source_header_text", "selection_rule", "verification_note", *BBOX_COLUMNS,
    "extraction_method", "extraction_status",
]
_MONTHS = {name.lower(): index for index, name in enumerate(calendar.month_name) if name}
_MONTH = "(?:" + "|".join(_MONTHS) + ")"
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_PERIOD = re.compile(rf"{_MONTH}|\b(?:FY|FISCAL YEAR|QUARTER\s*[1-4]|Q[1-4])\b", re.I)
_GEOGRAPHY = re.compile(r"(?:Total\*?|Total individuals|SPA\s*[1-8]|SPA Unknown|Multiple or No SPA|Multiple\s*SPA/No SPA\s*Specified|Multiple SPAs|No SPA Specified)", re.I)


def _text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def classify_metric(label: str, program: str) -> str | None:
    """Require an actual count metric and the requested event, not a topic hit."""
    metric = _text(label).lower()
    context = _text(program).lower()
    if len(metric) > 380 or not re.match(r"\*{0,2}number of\b", metric):
        return None
    # A retained-housing measure can describe people who previously secured
    # housing; that historical clause does not make retention a placement flow.
    # Reject a merged count/percentage heading rather than guessing its units.
    if re.search(r"\b(?:percentage|percent|remained|retain|retained|retention)\b", metric):
        return None
    if not re.search(r"\b(individuals|persons|people|participants|households|families|tay|inmates)\b", metric):
        return None
    if "newly engaged" in metric and ("outreach" in context or "unsheltered" in metric):
        return CATEGORIES[0]
    if ((re.search(r"\b(?:placed|placements|exited|exit|exits)\b", metric)
         and re.search(r"permanent(?: supportive)?\s+housing", metric))
            or re.search(r"\bsecured permanent(?: supportive)?\s+housing", metric)):
        return CATEGORIES[2]
    if re.search(r"\bplaced\s+in\s+housing\b", metric) and re.search(r"permanent(?: supportive)?\s+housing", context):
        return CATEGORIES[2]
    event = re.search(r"\b(?:entered|entering|admitted|placed|newly enrolled|new enrollment)\b", metric)
    interim_metric = re.search(r"(?:interim|crisis|bridge)(?:/crisis|/bridge)?\s*(?:or bridge\s*)?housing", metric)
    interim_program = re.search(r"interim housing|emergency shelter|\bE8\b|\bB7\b", program, re.I)
    if event and (interim_metric or interim_program):
        return CATEGORIES[1]
    return None


def _period_dates(label: str | None) -> tuple[str | None, str | None, str]:
    # A fiscal quarter may mean a cumulative fiscal-year window in these reports.
    # Never turn a quarter/FY header alone into calendar dates.
    text = _text(label)
    match = re.search(rf"\b({_MONTH})\s+(20\d{{2}})\s*(?:-|–|—|to)\s*({_MONTH})\s+(20\d{{2}})\b", text, re.I)
    if match:
        first, year1, last, year2 = match.groups()
        m1, m2, y1, y2 = _MONTHS[first.lower()], _MONTHS[last.lower()], int(year1), int(year2)
        if (y1, m1) <= (y2, m2):
            return f"{y1:04d}-{m1:02d}-01", f"{y2:04d}-{m2:02d}-{calendar.monthrange(y2, m2)[1]:02d}", "explicit_source_month_range"
    return None, None, "source_period_label_dates_unresolved" if text else "reporting_period_not_identified"


def _page_period(text: str) -> str | None:
    # Performance exhibit headings precede metric data. Restrict context to these
    # few lines so publication dates or unrelated narrative are not observations.
    for line in str(text).splitlines()[:7]:
        if _PERIOD.search(line) and re.search(r"20\d{2}", line) and len(line) <= 210:
            return line.strip()
    return None


def _value(token: str) -> tuple[float | None, str]:
    value = token.strip()
    if re.fullmatch(_NUMBER, value):
        return float(value.replace(",", "")), "exact_numeric_cell"
    match = re.fullmatch(rf"({_NUMBER})\s*\*+", value)
    if match:
        return float(match.group(1).replace(",", "")), "exact_count_with_provider_footnote_marker"
    match = re.match(rf"({_NUMBER})\s*\((?:out of|does not include|from)\b", value, re.I)
    if match:
        return float(match.group(1).replace(",", "")), "leading_count_before_provider_annotation"
    if not value or value.upper() in {"N/A", "NA", "-", "--", "—", "N/R", "N/D"}:
        return None, "source_blank_or_non_numeric_marker"
    return None, "mixed_or_unrecognized_source_token_not_coerced"


def _unit(label: str) -> str:
    text = _text(label).lower()
    if "households" in text:
        return "households"
    if "families" in text:
        return "families"
    return "people"


def _observation(cell: dict, category: str, program: str, metric: str,
                 geography: str | None, period: str | None, rule: str) -> dict:
    token = cell.get("source_text")
    token = token if isinstance(token, str) else ""
    value, value_basis = _value(token)
    start, end, basis = _period_dates(period)
    if re.search(r"\(from\b", token, re.I):
        # Explicit cell exceptions take precedence over a column's broad window.
        period = "\n".join(item for item in (period, token[token.lower().index("(from"):]) if item)
        start, end, basis = None, None, "source_cell_period_exception_dates_unresolved"
    row = {key: cell.get(key) for key in PROVENANCE_COLUMNS + CELL_KEY[1:] + BBOX_COLUMNS}
    row.update({
        "evidence_kind": "table_cell", "source_text_start": None,
        "source_text_end": None, "source_evidence_text": token,
        "selection_category": category, "program_label": program or None,
        "geography_label": geography, "geography_basis": "provider_geography_label" if geography else "program_total_geography_not_explicit",
        "source_metric_label": metric, "reported_value": token, "value": value,
        "value_basis": value_basis, "unit": _unit(metric), "period_label": period,
        "period_start": start, "period_end": end, "period_basis": basis,
        "source_header_text": "\n".join(item for item in (program, metric, period) if item),
        "selection_rule": rule, "extraction_method": cell.get("extraction_method"),
        "verification_note": None,
        "extraction_status": "selected_source_metric_machine_extracted",
    })
    return row


# Reviewed historical layouts whose source text has no reliable cell boundaries.
# Values are read from the archived text, never copied into these rules. Restrict
# to the actual full report and page: older appendices can reprint earlier counts.
_N = rf"(?P<value>{_NUMBER})"
_HISTORICAL_SPANS = [
    (3, 2, CATEGORIES[2], "people", r"E3 Partnerwith Cities to ExpandRapid Re-Housing", rf"{_N} clients have been housed", None),
    (4, 2, CATEGORIES[2], "households", r"B3 Partner with Cities to Expand Rapid Re-Housing", rf"{_N} households have been housed", None),
    (4, 2, CATEGORIES[1], "people", r"B7 Interim/Bridge Housing for Those Existing Institutions", rf"{_N} individuals have been placed\s+in a bed funded through this Strategy", r"Since the implementation of October 1, 2016"),
    (5, 2, CATEGORIES[2], "households", r"83: Partner with Cities to Expand RapidRe-Housing", rf"{_N} households have been housed", None),
    (5, 2, CATEGORIES[1], "people", r"B7: Interim/Bridge Housing for those Exiting Institutions", rf"{_N} individuals were placed into bridge housing", r"During this reporting period"),
    (6, 10, CATEGORIES[2], "people", r"B3: Partner with Cities to Expand Rapic", rf"housed: {_N}", r"outcomesfrom January2016 to July 14, 2017"),
    (6, 28, CATEGORIES[1], "people", r"InterimlBridge Housing forthose Exiting Institutions \(Strategy B7\)", rf"{_N} individuals were placed into bridge housing", r"During this reporting period"),
    (7, 24, CATEGORIES[1], "people", r"LAHSA Data:", rf"Numberofunduplicated individualsengagedwhosuccessfullyattaincrisisorbridge\s+housing {_N}", r"FY17-18\s+\(July1,2017—\s+Metrics September30,2017\)"),
    (7, 24, CATEGORIES[2], "people", r"LAHSA Data:", rf"Numberofunduplicatedindividualsengagedwhoarepermanentlyhoused\s+{_N}", r"FY17-18\s+\(July1,2017—\s+Metrics September30,2017\)"),
    (7, 25, CATEGORIES[2], "people", None, rf"Numberofpersonsplaced in permanenthousing: {_N}", r"In FY2016-2017"),
    (7, 25, CATEGORIES[2], "people", None, rf"Numberofpersons placed in permanenthousing: {_N}", r"From July2017- September302017"),
    (7, 25, CATEGORIES[1], "people", r"DHS/DMH:", rf"{_N}individualswere admittedto interim housing beds", r"firstquarterofMeasure Hfunding\s+fromJuly September2017"),
    (7, 25, CATEGORIES[1], "households", r"LAHSA:", rf"{_N} households wereadmitted to interim housing beds", r"firstquarterofMeasure H funding\s+from_July—_Setpember_2017"),
    (8, 35, CATEGORIES[2], "people", r"B3: Partnerwith Cities to\s+Expand Rapid Re-Housing", rf"Number of B3 participants with\s+permanent housing placements during {_N}\s+the reporting period", r"July December 2017 \(unless otherwise noted\)"),
    (8, 35, CATEGORIES[2], "people", r"B3: Partnerwith Cities to\s+Expand Rapid Re-Housing", rf"{_N}\s+B3: Partnerwith Cities to\s+Expand Rapid Re-Housing\s+Number of B3 participants that exited \(out of [\d,]+ exits from\s+\(RRH\) the RRH program to a permanent RRH in the reporting\s+housing destination period\)", r"July December 2017 \(unless otherwise noted\)"),
    (8, 38, CATEGORIES[2], "people", r"D7: Provide Services and Rental", rf"Number of D7 participants placed in\s+{_N}\s+housing", r"July December 2017 \(unless otherwise noted\)"),
    (8, 39, CATEGORIES[2], "people", r"E6: Countywide Outreach", rf"Numberofindividuals who were placed\s+{_N}\s+in permanent housing", r"July December 2017 \(unless otherwise noted\)"),
    (8, 39, CATEGORIES[1], "people", r"E8: Enhance the Emergency", rf"Number of participantswho entered\s+Shelter System crisis, bridge, or interim housing during {_N}\s+the reporting period", r"July December 2017 \(unless otherwise noted\)"),
    (8, 39, CATEGORIES[2], "people", r"E8: Enhance the Emergency", rf"Numberof participants who exited\s+in programs funded in whole orin part\s+crisis, bridge, or interim housing to\s+by Measure H\.\) {_N}\s+permanent housing during the reporting\s+period", r"July December 2017 \(unless otherwise noted\)"),
]


def _historical_page_spans(pages: pd.DataFrame) -> list[dict]:
    observations = []
    if not {"report_number", "original_filename"}.issubset(pages.columns):
        return observations
    for number, page_number, category, unit, program_pattern, pattern, period_pattern in _HISTORICAL_SPANS:
        candidates = pages[pages.report_number.eq(number) & pages.page_number.eq(page_number)
                           & pages.original_filename.str.match(rf"\d+_QR{number}_FullReport\.pdf", na=False)]
        for page in candidates.to_dict("records"):
            text = page.get("source_text") or ""
            matches = list(re.finditer(pattern, text))
            if not matches:
                continue  # Coverage QA reports omissions, never substitute values.
            if len(matches) != 1:
                raise ValueError("Historical HSH reviewed source span is ambiguous")
            match = matches[0]
            program_match = re.search(program_pattern, text) if program_pattern else None
            if program_pattern and program_match is None:
                raise ValueError("Historical HSH source program label changed")
            period_match = re.search(period_pattern, text) if period_pattern else None
            if period_pattern and period_match is None:
                raise ValueError("Historical HSH source reporting label changed")
            program = program_match.group() if program_match else None
            period = period_match.group() if period_match else None
            token = match.group("value")
            start, end, basis = _period_dates(period)
            row = {key: page.get(key) for key in PROVENANCE_COLUMNS}
            row.update(dict.fromkeys(BBOX_COLUMNS + ["table_number", "row_number", "column_number"]))
            row.update({
                "page_number": page_number, "evidence_kind": "page_text_span",
                "source_text_start": match.start(), "source_text_end": match.end(),
                "source_evidence_text": match.group(), "selection_category": category,
                "program_label": program, "geography_label": None,
                "geography_basis": "program_total_geography_not_explicit",
                "source_metric_label": match.group(), "reported_value": token,
                "value": float(token.replace(",", "")), "value_basis": "exact_numeric_token_in_reviewed_source_span",
                "unit": unit, "period_label": period, "period_start": start, "period_end": end,
                "period_basis": basis, "source_header_text": "\n".join(item for item in (program, period) if item),
                "selection_rule": "reviewed_historical_program_event_span_v1",
                "verification_note": (
                    "This summary prints 300; the report body on page 12 qualifies it as approximately 300. Preserve the source precision difference."
                    if number == 6 and page_number == 28 else None),
                "extraction_method": "provider_pdf_text_reviewed_span",
                "extraction_status": "selected_source_metric_machine_extracted",
            })
            observations.append(row)
    # The archived PDF visibly prints 441; its existing text layer says 44.J.
    # The correction is bounded to these immutable bytes and this exact token.
    # Reviewed rendering: output/qa/hsh_quarterly_reports/selected_flow_qr8_p39.png
    # SHA256 60c155295b97eeaad27ec7af1d4dab8a58db7c846a4dd06b36149235cacb0698.
    correction_pages = pages[pages.report_number.eq(8) & pages.page_number.eq(39)
                             & pages.original_filename.eq("1046017_QR8_FullReport.pdf")]
    for page in correction_pages.to_dict("records"):
        if page.get("checksum_sha256") != "d1b900399fc9c9a71f0fe119a34038898ac8d07a56aeeb87033a2030bbd79948":
            continue
        text = page["source_text"]
        match = re.search(r"Numberof individuals who were placed\s+44\.J\s+Homeless EngagementTeams \(HET\)\. in crisis or bridge housing", text)
        if not match:
            raise ValueError("QR8 visually reviewed numeric correction no longer matches its source text")
        period = "July December 2017 (unless otherwise noted)"
        if period not in text:
            raise ValueError("QR8 visually reviewed reporting-period label changed")
        row = {key: page.get(key) for key in PROVENANCE_COLUMNS}
        row.update(dict.fromkeys(BBOX_COLUMNS + ["table_number", "row_number", "column_number"]))
        row.update({
            "page_number": 39, "evidence_kind": "page_text_span",
            "source_text_start": match.start(), "source_text_end": match.end(),
            "source_evidence_text": match.group(), "selection_category": CATEGORIES[1],
            "program_label": "E6: Countywide Outreach", "geography_label": None,
            "geography_basis": "program_total_geography_not_explicit",
            "source_metric_label": match.group(), "reported_value": "44.J", "value": 441.0,
            "value_basis": "visually_verified_pdf_numeric_transcription", "unit": "people",
            "period_label": period, "period_start": None, "period_end": None,
            "period_basis": "source_period_label_dates_unresolved",
            "source_header_text": "E6: Countywide Outreach\n" + period,
            "selection_rule": "immutable_pdf_reviewed_numeric_correction_v1",
            "verification_note": "PDF page 39 visibly prints 441. Its text layer reads 44.J, retained in reported_value. See output/qa/hsh_quarterly_reports/selected_flow_qr8_p39.png and selected_flow_evidence_audit.json.",
            "extraction_method": "provider_pdf_text_with_reviewed_glyph_correction",
            "extraction_status": "selected_source_metric_machine_extracted",
        })
        observations.append(row)
    return observations


def select_flow_cells(cells: pd.DataFrame, pages: pd.DataFrame) -> pd.DataFrame:
    """Select exact source columns/rows with explicit metric and axis headers."""
    if cells.duplicated(CELL_KEY).any() or pages.duplicated(CELL_KEY[:2]).any():
        raise ValueError("HSH selected-flow input contains duplicate cell/page keys")
    page_text = {(r["report_id"], r["page_number"]): r["source_text"] for r in pages.to_dict("records")}
    selected: dict[tuple, dict] = {}
    for key, frame in cells.groupby(CELL_KEY[:3], sort=True):
        if key[:2] not in page_text:
            raise ValueError("HSH selected-flow source page is missing")
        grid = {(r["row_number"], r["column_number"]): r for r in frame.to_dict("records")}
        rows = sorted(frame.row_number.unique())
        columns = sorted(frame.column_number.unique())
        period = _page_period(page_text[key[:2]])
        def raw(r, c):
            value = grid.get((r, c), {}).get("source_text")
            return value if isinstance(value, str) else ""
        def add(cell, category, program, metric, geography, label, rule):
            source_key = tuple(cell[name] for name in CELL_KEY)
            row = _observation(cell, category, program, metric, geography, label, rule)
            if source_key in selected and selected[source_key] != row:
                raise ValueError("HSH cell matched conflicting selected-flow rules")
            selected[source_key] = row

        # SPA tables whose columns are metrics and rows are explicit geographies.
        geography_columns = [c for c in columns if sum(bool(_GEOGRAPHY.fullmatch(_text(raw(r, c)))) for r in rows) >= 2]
        for geo_column in geography_columns:
            geo_rows = [r for r in rows if _GEOGRAPHY.fullmatch(_text(raw(r, geo_column)))]
            last_column = min([c for c in geography_columns if c > geo_column] or [max(columns) + 1])
            blocks = []
            for row_number in geo_rows:
                if not blocks or row_number > blocks[-1][-1] + 1:
                    blocks.append([])
                blocks[-1].append(row_number)
            header_start = min(rows)
            for block in blocks:
                header_rows = [r for r in rows if header_start <= r < block[0]]
                program = "\n".join(raw(r, geo_column) for r in header_rows
                                    if _text(raw(r, geo_column)) not in {"", "CONNECT", "HOUSE", "STABILIZE"})
                for column in [c for c in columns if geo_column < c < last_column]:
                    metric = "\n".join(raw(r, column) for r in header_rows if _text(raw(r, column)))
                    category = classify_metric(metric, program)
                    if not category:
                        continue
                    for row_number in block:
                        cell = grid.get((row_number, column))
                        if cell:
                            add(cell, category, program, metric, raw(row_number, geo_column), period, "metric_column_explicit_geography_row")
                header_start = block[-1] + 1

        # Metric rows with period or geography columns. Only axis-labeled value
        # columns qualify; numeric prose/status grids have no such metric header.
        metric_headers = [(r, c) for r in rows for c in columns if _text(raw(r, c)).upper() == "METRIC"]
        for header, metric_column in metric_headers:
            stop = min([r for r, _ in metric_headers if r > header] or [max(rows) + 1])
            block_rows = [r for r in rows if header < r < stop]
            first_metric = next((r for r in block_rows if re.match(r"\*{0,2}Number of\b", _text(raw(r, metric_column)), re.I)), stop)
            axes = {}
            for column in columns:
                if column <= metric_column:
                    continue
                geography = raw(header, column)
                if _GEOGRAPHY.fullmatch(_text(geography)):
                    axes[column] = (geography, period)
                else:
                    # Some PDF headers split a single period over many ruled rows.
                    label = "\n".join(raw(r, column) for r in rows if r < first_metric and raw(r, column))
                    if _PERIOD.search(_text(label)) and re.search(r"20\d{2}", label):
                        axes[column] = (None, label)
            program = ""
            for row_number in block_rows:
                left = [raw(row_number, c) for c in columns if c < metric_column and _text(raw(row_number, c))]
                if left:
                    program = left[-1]
                metric = raw(row_number, metric_column)
                category = classify_metric(metric, program)
                if not category:
                    continue
                for column, (geography, label) in axes.items():
                    cell = grid.get((row_number, column))
                    if cell:
                        add(cell, category, program, metric, geography, label, "metric_row_explicit_axis_header")
    observations = list(selected.values()) + _historical_page_spans(pages)
    result = pd.DataFrame(observations, columns=OUTPUT_COLUMNS)
    if not result.empty:
        result = result.sort_values(CELL_KEY + ["source_text_start"], kind="stable").reset_index(drop=True)
        result["selection_index"] = result.groupby(CELL_KEY[:2], sort=False).cumcount() + 1
    return result


def clean_hsh_selected_flows(cache_dir: Path, output_path: Path) -> pd.DataFrame:
    """Write the narrow source-native data product and transparent coverage QA."""
    cache_dir, output_path = Path(cache_dir), Path(output_path)
    qa_path = cache_dir / "extraction_qa.json"
    evidence = json.loads(qa_path.read_text(encoding="utf-8")) if qa_path.exists() else {}
    checksums = {item["filename"]: item["checksum_sha256"] for item in evidence.get("outputs", [])}
    inputs = {}
    for filename in ("reports.parquet", "pages.parquet", "cells.parquet"):
        path = cache_dir / filename
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        if filename in checksums and checksum != checksums[filename]:
            raise ValueError(f"HSH cached extraction checksum changed: {filename}")
        inputs[filename] = checksum
    reports = pd.read_parquet(cache_dir / "reports.parquet")
    pages = pd.read_parquet(cache_dir / "pages.parquet")
    cells = pd.read_parquet(cache_dir / "cells.parquet")
    result = select_flow_cells(cells, pages)
    coverage = []
    for number in sorted(reports.report_number.unique()):
        group = result.loc[result.report_number.eq(number)]
        categories = {category: int(group.selection_category.eq(category).sum()) for category in CATEGORIES}
        coverage.append({"report_number": int(number), "selected_rows": len(group), "category_rows": categories,
                         "status": "selected_metrics_present" if len(group) else "no_reliably_recognized_selected_table_metrics",
                         "missing_categories": [name for name, count in categories.items() if not count]})
    qa = {"source_id": SOURCE_ID, "transformation_id": TRANSFORMATION_ID,
          "table": TABLE_NAME, "selected_rows": len(result), "input_checksums": inputs,
          "report_coverage": coverage, "limitations": [
              "Only the three requested count-flow families are retained; no full text, images, OCR payloads, unrelated metrics or analytical IDs.",
              "Unrecognized historical narratives or damaged grids are not converted into observations.",
              "Program, geography and cumulative/quarterly reporting windows remain provider-native; repeated vintages must not be summed.",
              "Unknown dates remain null; a fiscal-quarter label alone is not evidence of a three-month observation window.",
              "Source report number denotes the publisher page association; some attachments are crosslinked by the provider."]}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        result.to_parquet(temporary, index=False)
        qa["output_checksum_sha256"] = hashlib.sha256(temporary.read_bytes()).hexdigest()
        os.replace(temporary, output_path)
        output_path.with_name("selected_flow_qa.json").write_text(json.dumps(qa, indent=2), encoding="utf-8")
    finally:
        temporary.unlink(missing_ok=True)
    return result
