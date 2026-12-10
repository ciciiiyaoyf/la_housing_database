"""Exercise the actual builder schema reset, including retained acceptance maps."""
from __future__ import annotations

import duckdb
import pandas as pd
import pytest

from src.common.audit_publication import embed_audit
from src.common.transformation_log import record_transformations, transformation_run
from src.database.build import _reset_schemas_preserving_transformation_audit


SCHEMA_SQL = "\n".join(f"CREATE SCHEMA IF NOT EXISTS {schema};" for schema in
                       ["metadata", "raw", "clean", "analytics", "quality"])


@pytest.fixture
def accepted_audit(tmp_path):
    database = tmp_path / "candidate.duckdb"
    with duckdb.connect(str(database)) as con:
        con.execute("CREATE SCHEMA analytics")
        con.execute("CREATE TABLE analytics.synthetic_observations AS SELECT 1 AS value")
    with transformation_run(tmp_path, "old_run", tmp_path / "audit") as paths:
        for number in [1, 2]:
            record_transformations(tmp_path, [{
                "transformation_id": f"synthetic_method_{number}", "source_id": "synthetic_source",
                "output_file": f"synthetic_{number}.parquet", "code_module": "synthetic_fixture",
                "executed_at": "2026-12-10T18:00:00+00:00", "description": "Synthetic audit fixture",
            }], "cleaning")
        embed_audit(database, paths, run_id="old_publication", validation={"qa_error_checks": 0})
    return database, paths


def test_actual_schema_reset_preserves_history_and_invalidates_current_acceptance(accepted_audit):
    database, _ = accepted_audit
    with duckdb.connect(str(database)) as con:
        before_history = con.execute("SELECT * FROM metadata.transformation_history ORDER BY event_id").fetchall()
        before_publications = con.execute("SELECT * FROM metadata.transformation_publications").fetchall()
        _reset_schemas_preserving_transformation_audit(con, SCHEMA_SQL)
        assert con.execute("SELECT * FROM metadata.transformation_history ORDER BY event_id").fetchall() == before_history
        assert con.execute("SELECT * FROM metadata.transformation_publications").fetchall() == before_publications
        tables = set(con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='metadata'").fetchnumpy()["table_name"])
        assert "transformation_publication" not in tables
        assert "transformation_log" not in tables
        assert "transformation_audit_files" not in tables


def test_post_reset_embedding_rejects_deleting_a_previously_recorded_event(accepted_audit):
    database, paths = accepted_audit
    with duckdb.connect(str(database)) as con:
        _reset_schemas_preserving_transformation_audit(con, SCHEMA_SQL)
    # Both reduced files remain internally consistent, but erase prior history.
    for path in paths.values():
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        frame.iloc[:1].to_csv(path, index=False)
    with pytest.raises(ValueError, match="removes a previously accepted event"):
        embed_audit(database, paths, run_id="new_publication", validation={"qa_error_checks": 0})


def test_post_reset_embedding_retains_prior_publication_acceptance_map(accepted_audit):
    database, paths = accepted_audit
    with duckdb.connect(str(database)) as con:
        old_map = con.execute("SELECT accepted_event_ids_json FROM metadata.transformation_publications").fetchone()[0]
        _reset_schemas_preserving_transformation_audit(con, SCHEMA_SQL)
    embed_audit(database, paths, run_id="new_publication", validation={"qa_error_checks": 0})
    with duckdb.connect(str(database), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM metadata.transformation_publications").fetchone()[0] == 2
        assert con.execute("SELECT accepted_event_ids_json FROM metadata.transformation_publications WHERE publication_id='old_publication'").fetchone()[0] == old_map
        assert con.execute("SELECT publication_id FROM metadata.transformation_publication").fetchone()[0] == "new_publication"


def test_schema_reset_failure_rolls_back_old_data_and_audit(accepted_audit):
    database, _ = accepted_audit
    with duckdb.connect(str(database)) as con:
        with pytest.raises(duckdb.Error):
            _reset_schemas_preserving_transformation_audit(con, "INVALID SQL FOR FAILURE TEST")
        assert con.execute("SELECT value FROM analytics.synthetic_observations").fetchone()[0] == 1
        assert con.execute("SELECT publication_id FROM metadata.transformation_publication").fetchone()[0] == "old_publication"
        assert con.execute("SELECT count(*) FROM metadata.transformation_history").fetchone()[0] == 2
