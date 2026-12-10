-- Run against database/housing.duckdb. Only the three requested flow families
-- are active; original programs, periods, units and geographies stay distinct.
SELECT selection_category, count(*) AS source_observations,
       count(DISTINCT report_number) AS report_groups
FROM raw.hsh_quarterly_flows
GROUP BY selection_category;

SELECT report_number, original_filename, page_count, selected_flow_count,
       source_url, source_report_page_url, source_publication_date,
       retrieved_at, checksum_sha256
FROM raw.hsh_quarterly_reports
ORDER BY report_number, original_filename;

-- Inspect exact source labels and values. Do not sum overlapping programs or
-- interpret a program's Total row as the whole county population.
SELECT report_number, selection_category, program_label, geography_label,
       source_metric_label, reported_value, value, unit, period_label,
       period_start, period_end, page_number, source_url
FROM raw.hsh_quarterly_flows
ORDER BY report_number, original_filename, page_number, selection_index;
