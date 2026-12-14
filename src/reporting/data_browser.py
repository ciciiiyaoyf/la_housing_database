"""Local, read-only CSV browser backed by the reproducible query functions."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import tempfile
from urllib.parse import parse_qs, urlsplit
import webbrowser

import duckdb

from src.common.config import ROOT, load_config
from src.harmonization.nine_constructions import CONTEXT_COLUMNS, read_nine_constructions_contract
from src.reporting.browser_categories import variable_category
from src.reporting.query import (
    DATASETS, TABLE_DATASETS, _observation_query, _observation_relation,
    _row_geography_filters, _table_query,
    export_catalog, export_observations, export_table,
    list_datasets, list_options, query_catalog,
)


DATASET_LABELS = {
    "main": "Source observations — General layer",
    "version-a": "Housing finance — Version A benchmark",
    "version-b": "Housing finance — Version B monthly history",
    "version-c": "Housing finance — Version C real-time vintages",
    "county-monthly": "LA County housing — Monthly",
    "comparable-county-monthly": "LA and comparable counties — Monthly",
    "zip-monthly": "Postal ZIP housing — Monthly",
    "county-annual": "County controls — Annual",
    "zcta-annual": "Census ZCTA controls — Annual",
    "county-quarterly": "County controls — Quarterly",
    "state-monthly": "State controls — Monthly",
    "state-quarterly": "State panel — Quarterly",
    "state-annual": "State controls — Annual",
    "metro-monthly": "Metro controls — Monthly",
    "metro-quarterly": "Metro panel — Quarterly",
    "metro-quarterly-controls": "Metro controls — Quarterly",
    "macro-monthly": "Macro and financial controls — Monthly",
    "coc-annual": "Continuum of Care controls — Annual",
    "zip-regimes-quarterly": "ZIP market classifications — Quarterly",
    "zip-regime-summary-quarterly": "ZIP market summary — Quarterly",
    "zip-regime-transitions-quarterly": "ZIP market transitions — Quarterly",
    "homebuying-scenarios": "Homebuying cost scenarios",
    "nine-constructions": "Nine housing constructions — All geographies and periods",
}
MULTI_FILTERS = {
    "domain": "domains", "layer": "layers", "geography": "geographies",
    "frequency": "frequencies", "native_frequency": "native_frequencies",
    "unit": "units", "temporal_type": "temporal_types", "geo_id": "geo_ids",
    "variable": "variable_ids",
}
PREVIEW_GROUP_LABELS = {
    "county_monthly": "County monthly",
    "zip_monthly": "ZIP monthly",
    "zip_regime_quarterly": "ZIP quarterly regimes",
    "zip_regime_summary_quarterly": "Quarterly regime summary",
    "zip_regime_transition_quarterly": "Quarterly regime transitions",
}


def request_filters(params: dict[str, list[str]]) -> tuple[str, str, dict]:
    """Translate browser controls to the same typed filters used by the CLI."""
    kind = params.get("kind", ["table"])[0]
    dataset = params.get("dataset", ["county-monthly"])[0]
    allowed = TABLE_DATASETS if kind == "table" else DATASETS if kind == "observations" else {}
    if dataset not in allowed:
        raise ValueError("Choose a supported dataset.")
    filters = {
        argument: tuple(value for value in params.get(name, ()) if value)
        for name, argument in MULTI_FILTERS.items()
    }
    for name in ("proxy", "constructed"):
        value = params.get(name, [""])[0]
        if value not in ("", "true", "false"):
            raise ValueError(f"Choose Yes, No, or All for {name}.")
        filters[name] = None if not value else value == "true"
    for name in ("start_date", "end_date"):
        filters[name] = params.get(name, [""])[0] or None
    return kind, dataset, filters


def selected_query(connection, kind: str, dataset: str, filters: dict):
    if kind == "table":
        return _table_query(connection, dataset=dataset, _browser_public_only=True, **filters)
    sql, parameters = _observation_query(connection, dataset=dataset, _browser_public_only=True, **filters)
    ids = connection.execute(
        f"SELECT DISTINCT variable_id FROM ({sql}) selected", parameters
    ).fetchnumpy()["variable_id"].tolist()
    metadata = query_catalog(connection, variable_ids=ids) if ids else query_catalog(connection).iloc[:0]
    return sql, parameters, metadata


def variable_options(connection, kind: str, dataset: str, geographies=()) -> list[dict[str, str | int]]:
    """List only IDs represented by the selected dataset and actual geography."""
    if kind == "table":
        if dataset not in TABLE_DATASETS:
            raise ValueError("Choose a supported dataset.")
        sql, parameters, metadata = _table_query(
            connection, dataset=dataset, geographies=geographies, _browser_public_only=True,
        )
        if "row_identifier_column" in metadata:
            # Scenario prices and assumptions share value columns, but their
            # variable IDs belong to particular rows and geographies.
            row_keys = sorted(set(metadata["row_identifier_column"]) - {""})
            quoted_keys = ['"' + key.replace('"', '""') + '"' for key in row_keys]
            projection = ', '.join(quoted_keys) if row_keys else "1"
            records = connection.execute(
                f"SELECT DISTINCT {projection} FROM ({sql}) selected", parameters
            ).fetchall()
            present = {key: {row[index] for row in records} for index, key in enumerate(row_keys)}
            metadata = metadata.loc[metadata.apply(
                lambda row: bool(records) and (
                    not row["row_identifier_column"]
                    or row["row_identifier_value"] in present[row["row_identifier_column"]]
                ), axis=1
            )]
        elif geographies and connection.execute(
            f"SELECT 1 FROM ({sql}) selected LIMIT 1", parameters
        ).fetchone() is None:
            metadata = metadata.iloc[:0]
    elif kind == "observations" and dataset in DATASETS:
        table = _observation_relation(connection, dataset, browser_public_only=True)
        columns = [row[0] for row in connection.execute(f"DESCRIBE {table}").fetchall()]
        clauses, parameters = _row_geography_filters(
            connection, columns, geographies=geographies, alias="q"
        )
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        ids = {row[0] for row in connection.execute(
            f"SELECT DISTINCT variable_id FROM {table} q{where}", parameters
        ).fetchall()}
        metadata = query_catalog(connection)
        metadata = metadata.loc[metadata["variable_id"].isin(ids)]
    else:
        raise ValueError("Choose a supported dataset.")
    options = []
    category_order = {}
    for row in metadata.drop_duplicates("variable_id").fillna("").to_dict("records"):
        variable_id = str(row["variable_id"])
        display_name = str(row.get("display_name", "")).strip()
        label = f"{display_name} ({variable_id})" if display_name and display_name != variable_id else variable_id
        category = variable_category(dataset, row)
        category_order[category.category_id] = category.order
        option: dict[str, str | int] = {
            "value": variable_id, "label": label,
            "category_id": category.category_id, "category_label": category.category_label,
        }
        if dataset == "nine-constructions":
            number = str(row.get("construction_number", "")).strip().removesuffix(".0")
            name = str(row.get("construction_name", "")).strip()
            if number:
                option["construction_number"] = int(number)
            if name:
                option["construction_name"] = name
        options.append(option)
    return sorted(options, key=lambda option: (
        category_order[option["category_id"]], str(option["category_label"]).casefold(),
        str(option["label"]).casefold(), option["value"],
    ))


def _construction_preview_groups(connection, sql, parameters, columns, metadata) -> dict:
    """Sample each native row type without changing the query or export values.

    Column applicability comes from the source contract, never from whether a
    preview happens to contain nonmissing values. Per-row measure applicability
    remains available through ``applicable_variable_ids``.
    """
    contract = read_nine_constructions_contract(ROOT)
    rows_per_group = contract.get("browser_preview", {}).get("rows_per_group", 20)
    if type(rows_per_group) is not int or not 1 <= rows_per_group <= 20:
        raise ValueError("Nine-constructions browser rows_per_group must be an integer from 1 to 20")
    counts = dict(connection.execute(
        f"SELECT row_type, count(*) FROM ({sql}) selected GROUP BY row_type", parameters,
    ).fetchall())
    sources = contract["sources"]
    unknown = set(counts) - {source["row_type"] for source in sources}
    if unknown:
        raise ValueError(f"Unexpected nine-constructions preview row types: {sorted(unknown)}")
    measures = metadata["table_column"].tolist()
    variable_ids = dict(zip(metadata["table_column"], metadata["variable_id"]))
    provenance = [column for column in columns if (
        column.startswith(("source_", "market_regime_model_"))
        or column in {"retrieved_at", "checksum_sha256", "latest_source_vintage", "applicable_variable_ids"}
        or column.endswith(("_source_vintage", "_source_filename", "_checksum_sha256", "_retrieved_at"))
    )]
    groups = []
    for source in sources:
        row_type = source["row_type"]
        if row_type not in counts:
            continue
        applicable = {
            *CONTEXT_COLUMNS, source["date_column"], source["id_column"],
            *source["key_columns"], *source["variable_columns"], *source["context_columns"],
        }
        group_columns = list(dict.fromkeys(
            column for column in ["date", "geo_id", "frequency", *measures, *columns]
            if column in columns and column in applicable
        ))
        quoted = lambda column: '"' + column.replace('"', '""') + '"'
        order = ["\"date\" DESC"] + [
            quoted(column) for column in (
                "geo_id", "regime_id", "from_regime_id", "to_regime_id", "source_row_key",
            ) if column in columns
        ]
        frame = connection.execute(
            f"SELECT {', '.join(map(quoted, group_columns))} FROM ({sql}) selected "
            f"WHERE row_type = ? ORDER BY {', '.join(order)} LIMIT {rows_per_group}",
            [*parameters, row_type],
        ).fetchdf()
        group_measures = [column for column in measures if column in source["variable_columns"]]
        coverage = {}
        if group_measures:
            expressions = []
            for column in group_measures:
                expressions.extend([
                    f"count({quoted(column)})",
                    "count(*) FILTER (WHERE list_contains(string_split(applicable_variable_ids, '|'), ?))",
                    f"min(CAST(date AS DATE)) FILTER (WHERE {quoted(column)} IS NOT NULL)",
                    f"max(CAST(date AS DATE)) FILTER (WHERE {quoted(column)} IS NOT NULL)",
                ])
            values = connection.execute(
                f"WITH selected AS ({sql}) SELECT {', '.join(expressions)} "
                "FROM selected WHERE row_type = ?",
                [*parameters, *(variable_ids[column] for column in group_measures), row_type],
            ).fetchone()
            for index, column in enumerate(group_measures):
                count, applicable_count, first_date, last_date = values[index * 4:index * 4 + 4]
                coverage[column] = {
                    "nonmissing_count": count, "applicable_count": applicable_count,
                    "first_value_date": first_date.isoformat() if first_date is not None else None,
                    "last_value_date": last_date.isoformat() if last_date is not None else None,
                }
        groups.append({
            "row_type": row_type, "label": PREVIEW_GROUP_LABELS[row_type],
            "row_count": counts[row_type], "columns": group_columns,
            "rows": json.loads(frame.to_json(orient="records", date_format="iso")),
            "has_more": counts[row_type] > len(frame),
            "measure_coverage": coverage,
        })
    return {
        "preview_groups": groups, "total_matching_rows": sum(counts.values()),
        "measure_columns": measures, "provenance_columns": provenance,
    }


def preview(connection, kind: str, dataset: str, filters: dict) -> dict:
    sql, parameters, metadata = selected_query(connection, kind, dataset, filters)
    frame = connection.execute(f"SELECT * FROM ({sql}) selected LIMIT 21", parameters).fetchdf()
    notes = []
    omitted = metadata.attrs.get("unclassified_columns", [])
    if omitted:
        notes.append("Unregistered measure columns omitted: " + ", ".join(omitted))
    if kind == "observations" and dataset == "version-c":
        notes.append("All information cutoffs are retained; check vintage fields before combining rows.")
    grouped = {}
    if kind == "table" and dataset == "nine-constructions":
        grouped = _construction_preview_groups(connection, sql, parameters, frame.columns.tolist(), metadata)
        notes.append(
            "This dataset combines distinct county-month, ZIP-month, and quarterly regime rows. "
            "Each preview group shows its latest matching rows (up to 20) and only its native columns. "
            "Not applicable means a measure does not apply to that row's geography or row type; "
            "Missing means an applicable value is absent. applicable_variable_ids distinguishes them. "
            "Periods and geographies are not converted or filled. The CSV retains all matching "
            "rows and original blanks; preview groups do not filter the download. Leave all "
            "filters on All and dates blank to download the complete nine-family product."
        )
    return {
        "columns": frame.columns.tolist(),
        "rows": json.loads(frame.head(20).to_json(orient="records", date_format="iso")),
        "metadata_count": len(metadata), "has_more": len(frame) > 20, "notes": notes, **grouped,
    }


class BrowserServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, database: Path, page: Path):
        self.database = database.resolve()
        self.page = page.resolve()
        super().__init__(address, BrowserHandler)


class BrowserHandler(BaseHTTPRequestHandler):
    server: BrowserServer

    def _headers(self, status: int, content_type: str, length: int, filename: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_GET(self) -> None:
        host = self.headers.get("Host", "")
        port = self.server.server_port
        origin = self.headers.get("Origin")
        if host not in {f"localhost:{port}", f"127.0.0.1:{port}"} or (
            origin and origin not in {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
        ) or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._json({"error": "Open this browser from its local launcher."}, 403)
            return
        parsed = urlsplit(self.path)
        params = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                body = self.server.page.read_bytes()
                self._headers(200, "text/html; charset=utf-8", len(body))
                self.wfile.write(body)
                return
            with duckdb.connect(str(self.server.database), read_only=True) as connection:
                connection.execute("SET threads=2")
                if parsed.path == "/api/datasets":
                    frame = list_datasets(connection)
                    rows = frame.to_dict("records")
                    for row in rows:
                        row["label"] = DATASET_LABELS.get(row["dataset"], row["dataset"])
                    self._json({"datasets": rows})
                    return
                if parsed.path == "/api/options":
                    kind, dataset, _ = request_filters(params)
                    field = params.get("field", [""])[0]
                    if field == "variable":
                        self._json({"options": variable_options(
                            connection, kind, dataset, geographies=params.get("geography", ())
                        )})
                        return
                    frame = list_options(
                        connection, field, kind=kind,
                        dataset=dataset, geographies=params.get("geography", ()),
                        _browser_public_only=True,
                    )
                    self._json({"options": [
                        {"value": str(value), "label": str(value)} for value in frame["value"]
                    ]})
                    return
                if parsed.path not in {"/api/preview", "/api/download", "/api/definitions"}:
                    self._json({"error": "Page not found."}, 404)
                    return
                kind, dataset, filters = request_filters(params)
                if parsed.path == "/api/preview":
                    self._json(preview(connection, kind, dataset, filters))
                    return
                # Export and validate fully before sending HTTP success. This
                # uses the identical query/export functions as the command line.
                with tempfile.TemporaryDirectory(prefix="la-housing-csv-") as temporary:
                    output = Path(temporary) / f"{dataset}.csv"
                    if parsed.path == "/api/definitions":
                        _, _, metadata = selected_query(connection, kind, dataset, filters)
                        output = output.with_name(f"{dataset}.variables.csv")
                        export_catalog(metadata, output)
                    elif kind == "table":
                        export_table(connection, output, dataset=dataset, _browser_public_only=True, **filters)
                    else:
                        export_observations(connection, output, dataset=dataset, _browser_public_only=True, **filters)
                    self._headers(200, "text/csv; charset=utf-8", output.stat().st_size, output.name)
                    with output.open("rb") as handle:
                        shutil.copyfileobj(handle, self.wfile)
        except (ValueError, OSError, duckdb.Error) as exc:
            self._json({"error": str(exc)}, 400)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)
    config = load_config()
    database = args.database or config.root / config.pipeline["database_path"]
    if not database.is_file():
        parser.error(f"Database not found: {database}")
    page = ROOT / "scripts" / "data_browser.html"
    with BrowserServer(("127.0.0.1", args.port), database, page) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"LA Housing Data Browser: {url}\nKeep this window open. Press Ctrl+C to stop.", flush=True)
        if args.open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
