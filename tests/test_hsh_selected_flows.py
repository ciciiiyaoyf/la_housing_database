from pathlib import Path

import pandas as pd
import pytest

from src.cleaning.hsh_selected_flows import (
    CATEGORIES, OUTPUT_COLUMNS, _period_dates, classify_metric,
    clean_hsh_selected_flows, select_flow_cells,
)


def fixture_table(matrix, text="Performance Data\nJuly 2024 - December 2024"):
    cells = []
    for row, values in enumerate(matrix, 1):
        for column, value in enumerate(values, 1):
            cells.append({
                "report_id": "fixture", "report_number": 32, "source_id": "hsh_county_quarterly_reports",
                "page_number": 35, "table_number": 1, "row_number": row,
                "column_number": column, "source_text": value,
                "checksum_sha256": "abc", "source_filename": "archive.pdf",
                "source_url": "https://official.example/report.pdf", "extraction_method": "pdfplumber_ruled_lines_v1",
            })
    pages = pd.DataFrame([{"report_id": "fixture", "page_number": 35, "source_text": text}])
    return pd.DataFrame(cells), pages


@pytest.mark.parametrize("metric,program,expected", [
    ("Number of individuals newly engaged during reporting period", "Countywide Outreach System", CATEGORIES[0]),
    ("Number of individuals newly engaged during reporting period", "Employment", None),
    ("Number of individuals newly enrolled in the program", "Interim Housing (LAHSA)", CATEGORIES[1]),
    ("Number of individuals newly enrolled in CBEST", "Benefits Advocacy", None),
    ("Number of individuals who entered E8 interim/crisis/bridge housing programs in the reporting period", "E8", CATEGORIES[1]),
    ("Number of individuals who are placed in crisis or bridge housing", "Outreach", CATEGORIES[1]),
    ("Number of persons that exited to permanent housing destination", "Interim Housing", CATEGORIES[2]),
    ("Percentage of persons that exited to permanent housing destination", "Interim Housing", None),
    ("Number of individuals active in the program", "Interim Housing", None),
    ("Number of individuals linked to a permanent housing resource", "Outreach", None),
    ("Number of households placed in permanent housing", "Rapid Rehousing", CATEGORIES[2]),
    ("Number of participants who secured permanent housing during the reporting period with or without a Time-Limited Subsidy", "Time-Limited Subsidies (LAHSA)", CATEGORIES[2]),
    ("Number of participants who remained in permanent housing", "Permanent Housing", None),
    ("Number of participants who secured housing during the reporting period and remained in permanent housing upon exiting", "Time-Limited Subsidies", None),
    ("Number of participants who secured permanent housing Percentage of participants who remained in permanent housing", "Time-Limited Subsidies", None),
    ("Number of housing units placed in service", "Permanent Housing", None),
])
def test_precise_metric_classification(metric, program, expected):
    assert classify_metric(metric, program) == expected


def test_select_only_requested_columns_and_exact_tokens():
    cells, pages = fixture_table([
        ["Countywide Outreach System", "Number of individuals initiated contact", "Number of individuals newly engaged during reporting period", "Number of individuals who are placed in permanent housing"],
        ["Total", "999", " 0012 ", "40"],
        ["SPA 1", "300", "N/A", "2"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 4
    assert set(result.column_number) == {3, 4}
    assert result.loc[result.reported_value.eq(" 0012 "), "value"].iloc[0] == 12
    assert result.loc[result.reported_value.eq("N/A"), "value"].isna().all()
    assert set(result.period_start) == {"2024-07-01"}
    assert "source_page_text" not in result and "variable_id" not in result
    assert not result.source_header_text.str.contains("initiated contact").any()


def test_row_metric_preserves_period_columns_and_program():
    cells, pages = fixture_table([
        ["PROGRAM", "METRIC", "JULY 2022 TO JUNE 2023", "QUARTER 2 FY 2024-25"],
        ["Interim Housing", "Number of individuals newly enrolled in the program", "10", "15"],
        [None, "Number of individuals active in the program", "900", "999"],
        [None, "Number of persons that exited to permanent housing destination", "2", "3"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 4
    assert set(result.program_label) == {"Interim Housing"}
    assert result.geography_label.isna().all()
    assert result.loc[result.column_number.eq(4), "period_start"].isna().all()
    assert set(result.loc[result.column_number.eq(4), "period_label"]) == {"QUARTER 2 FY 2024-25"}


def test_geography_columns_and_no_broadcast():
    cells, pages = fixture_table([
        ["Strategy", "Metric", "Total*", "SPA 1", "SPA 2"],
        ["E6: Countywide Outreach System", "Number of individuals who were placed in permanent housing", "15", "7", "8"],
        ["E8: Emergency Shelter", "Number of individuals who entered interim housing", "10", "6", "4"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 6
    assert set(result.geography_label) == {"Total*", "SPA 1", "SPA 2"}
    assert not result.columns.str.contains("geo_id").any()


def test_multiple_program_blocks_do_not_duplicate_geographies():
    cells, pages = fixture_table([
        ["Interim Housing", "Number of individuals newly enrolled in the program"],
        ["Total", "10"], ["SPA 1", "4"],
        ["B7: Interim Housing", "Number of individuals newly enrolled in the program"],
        ["Total", "8"], ["SPA 1", "3"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 4
    assert result.groupby("program_label").size().to_dict() == {"Interim Housing": 2, "B7: Interim Housing": 2}


def test_side_by_side_programs_never_borrow_neighbor_heading():
    cells, pages = fixture_table([
        ["B7: Interim Housing", "Number of persons that exited to permanent housing destination", "D7: Permanent Supportive Housing", "Number of D7 participants newly placed in housing***"],
        ["Total", "8", "Total", "40"], ["SPA 1", "3", "SPA 1", "5"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 4
    assert result.selection_category.eq(CATEGORIES[2]).all()
    assert result[result.column_number.eq(4)].program_label.eq("D7: Permanent Supportive Housing").all()


def test_fragmented_metric_header_is_read_only_with_its_geography_column():
    cells, pages = fixture_table([
        ["Countywide Outreach", "Number of unduplicated"],
        ["System", "individuals newly"], [None, "engaged during reporting period"],
        ["Total", "15710"], ["SPA 1", "1616"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 2
    assert result.selection_category.eq(CATEGORIES[0]).all()
    assert result.source_metric_label.iloc[0] == "Number of unduplicated\nindividuals newly\nengaged during reporting period"


def test_fragmented_period_header_preserved():
    cells, pages = fixture_table([
        [None, None, "Q1 of"], ["STRATEGY", "METRIC", "FISCAL YEAR"],
        [None, None, "2023/2024"], [None, None, "(July-September 2023)"],
        ["E6: Countywide Outreach System", "Number of individuals newly engaged during reporting period", "200"],
    ])
    result = select_flow_cells(cells, pages)
    assert len(result) == 1
    assert result.period_label.iloc[0] == "Q1 of\nFISCAL YEAR\n2023/2024\n(July-September 2023)"
    assert result.period_start.isna().all()


def test_numeric_prose_without_axis_header_is_not_selected():
    cells, pages = fixture_table([["Interim Housing", "Number of individuals newly enrolled in the program", "50"]])
    assert select_flow_cells(cells, pages).empty


def test_unknown_and_cumulative_periods_not_invented():
    assert _period_dates("Quarter 2 Fiscal Year 2023-2024")[:2] == (None, None)
    assert _period_dates(None)[:2] == (None, None)
    assert _period_dates("July 2023 - June 2024")[:2] == ("2023-07-01", "2024-06-30")


def test_compound_count_preserves_denominator_note():
    cells, pages = fixture_table([
        ["E8: Emergency Shelter", "Number of persons that exited to permanent housing destination"],
        ["Total", "458\n(out of 2,399 exits = 19%)"], ["SPA 1", "N/A"],
    ])
    result = select_flow_cells(cells, pages)
    assert result.value.iloc[0] == 458
    assert result.reported_value.iloc[0] == "458\n(out of 2,399 exits = 19%)"
    assert result.unit.eq("people").all()


def test_annotated_count_and_cell_period_exception_preserved():
    cells, pages = fixture_table([
        ["Strategy", "METRIC", "July 2017 - June 2018"],
        ["Jail in Reach", "Number of participants placed in bridge housing", "723\n(from 9/14/17- 6/30/18)"],
        ["Permanent Housing", "Number of persons placed in permanent housing", "148*"],
        [None, "Number of persons that exited to permanent housing destination", "1,329\n(out of 3,159 exits) = 42%"],
    ])
    result = select_flow_cells(cells, pages)
    assert list(result.value) == [723, 148, 1329]
    assert pd.isna(result.iloc[0].period_start)
    assert result.iloc[0].period_basis == "source_cell_period_exception_dates_unresolved"
    assert result.iloc[2].reported_value.endswith("42%")


def test_historical_span_exact_source_offsets_and_no_neighbor_numbers():
    text = "B7: Interim/Bridge Housing for those Exiting Institutions\nDuring this reporting period 196 individuals were placed into bridge housing. Other 900 people received services."
    cells, pages = fixture_table([["unstructured"]], text)
    pages["report_number"] = 5
    pages["page_number"] = 2
    pages["original_filename"] = "1046005_QR5_FullReport.pdf"
    cells["page_number"] = 2
    result = select_flow_cells(cells, pages)
    assert len(result) == 1
    row = result.iloc[0]
    assert row.evidence_kind == "page_text_span"
    assert row.value == 196 and row.unit == "people"
    assert text[int(row.source_text_start):int(row.source_text_end)] == row.source_evidence_text
    assert "900" not in row.source_evidence_text
    assert row.selection_index == 1 and pd.isna(row.table_number)
    assert pd.isna(row.period_start)


def test_historical_span_requires_reviewed_full_report_identity():
    text = "B7: Interim/Bridge Housing for those Exiting Institutions\nDuring this reporting period 196 individuals were placed into bridge housing."
    cells, pages = fixture_table([["unstructured"]], text)
    pages["report_number"] = 5
    pages["page_number"] = 2
    pages["original_filename"] = "QR5_reprinted_prior_report.pdf"
    cells["page_number"] = 2
    assert select_flow_cells(cells, pages).empty


def test_duplicate_or_missing_page_rejected():
    cells, pages = fixture_table([["a", "b"]])
    with pytest.raises(ValueError, match="duplicate"):
        select_flow_cells(pd.concat([cells, cells]), pages)
    with pytest.raises(ValueError, match="missing"):
        select_flow_cells(cells, pages.iloc[:0])


def test_cache_checksum_failure_preserves_existing_selected_output(tmp_path):
    import json
    for name in ("reports", "pages", "cells"):
        pd.DataFrame({"a": [1]}).to_parquet(tmp_path / f"{name}.parquet")
    (tmp_path / "extraction_qa.json").write_text(json.dumps({"outputs": [{"filename": "reports.parquet", "checksum_sha256": "invalid"}]}))
    output = tmp_path / "selected_flows.parquet"
    output.write_bytes(b"existing")
    with pytest.raises(ValueError, match="checksum"):
        clean_hsh_selected_flows(tmp_path, output)
    assert output.read_bytes() == b"existing"


def test_output_schema_is_narrow():
    assert "selection_category" in OUTPUT_COLUMNS
    assert not {"source_page_text", "source_text", "ocr_text", "pdf_metadata_json", "variable_id"} & set(OUTPUT_COLUMNS)


def test_local_qr32_selection_if_cache_available():
    cache = Path("data/interim/hsh_quarterly_reports")
    if not (cache / "cells.parquet").exists():
        pytest.skip("Local source cache is optional")
    cells = pd.read_parquet(cache / "cells.parquet", filters=[("report_number", "=", 32), ("page_number", "=", 35)])
    pages = pd.read_parquet(cache / "pages.parquet", filters=[("report_number", "=", 32), ("page_number", "=", 35)])
    result = select_flow_cells(cells, pages)
    assert len(result) == 30
    totals = result[result.geography_label.eq("Total")].set_index("selection_category").value.to_dict()
    assert totals == dict(zip(CATEGORIES, [4876.0, 1050.0, 163.0], strict=True))


def test_local_qr32_bridge_block_excludes_active_and_all_exits():
    cache = Path("data/interim/hsh_quarterly_reports")
    if not (cache / "cells.parquet").exists():
        pytest.skip("Local source cache is optional")
    cells = pd.read_parquet(cache / "cells.parquet", filters=[("report_number", "=", 32), ("page_number", "=", 36)])
    pages = pd.read_parquet(cache / "pages.parquet", filters=[("report_number", "=", 32), ("page_number", "=", 36)])
    result = select_flow_cells(cells, pages)
    assert len(result) == 29
    assert not set(result[result.geography_label.eq("Total")].value) & {242, 114}
    assert set(result[result.geography_label.eq("Total")].value) == {2791, 1142, 15}


def test_local_qr32_permanent_placements_exclude_retention_and_percentages():
    cache = Path("data/interim/hsh_quarterly_reports")
    if not (cache / "cells.parquet").exists():
        pytest.skip("Local source cache is optional")
    cells = pd.read_parquet(cache / "cells.parquet", filters=[("report_number", "=", 32), ("page_number", "=", 38)])
    pages = pd.read_parquet(cache / "pages.parquet", filters=[("report_number", "=", 32), ("page_number", "=", 38)])
    result = select_flow_cells(cells, pages)
    assert len(result) == 20
    assert set(result[result.geography_label.eq("Total")].value) == {1926, 674}
    assert not result.source_metric_label.str.contains("remained|percentage", case=False).any()
    assert not result.reported_value.str.contains("%", regex=False).any()


def test_local_reviewed_historical_counts_and_precision():
    cache = Path("data/interim/hsh_quarterly_reports")
    if not (cache / "pages.parquet").exists():
        pytest.skip("Local source cache is optional")
    from src.cleaning.hsh_selected_flows import _historical_page_spans
    pages = pd.read_parquet(cache / "pages.parquet", filters=[("report_number", "<=", 8)])
    result = pd.DataFrame(_historical_page_spans(pages))
    assert len(result) == 20
    assert set(result.report_number) == set(range(3, 9))
    corrected = result[result.value_basis.eq("visually_verified_pdf_numeric_transcription")].iloc[0]
    assert corrected.value == 441 and corrected.reported_value == "44.J"
    assert "approximately 300" in result[(result.report_number.eq(6)) & (result.page_number.eq(28))].verification_note.iloc[0]
    for row in result.to_dict("records"):
        text = pages[(pages.report_id.eq(row["report_id"])) & pages.page_number.eq(row["page_number"])].source_text.iloc[0]
        assert text[row["source_text_start"]:row["source_text_end"]] == row["source_evidence_text"]
