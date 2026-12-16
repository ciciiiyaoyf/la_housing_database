"""Recover an absent generated Parquet from the project's own physical DuckDB table."""
from __future__ import annotations

import hashlib
import os
import re
from uuid import uuid4

from src.common.finance_checkpoint import _inside


def quoted(table):
    if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*", table):
        raise ValueError(f"Unexpected table identifier: {table}")
    return ".".join('"' + part + '"' for part in table.split("."))


def signature(con, source, parameters=None):
    parameters = parameters or []
    schema = [row[:2] for row in con.execute("DESCRIBE SELECT * FROM " + source, parameters).fetchall()]
    stats = con.execute("SELECT count(*), bit_xor(hash(t)), sum(hash(t)::HUGEINT) FROM " + source + " t", parameters).fetchone()
    return {"schema": schema, "rows": stats[0], "row_hash_xor": stats[1], "row_hash_sum": stats[2]}


def restore(con, root, relative, table, expected, *, fingerprint=signature, validate=None):
    destination = _inside(root, root / relative)
    if not relative.startswith(("data/final/", "data/clean/", "data/interim/")) or destination.suffix != ".parquet":
        raise ValueError("Restoration destination is not an allowed generated Parquet")
    if destination.exists():
        raise FileExistsError(f"Existing file preserved: {relative}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _inside(root, destination.with_name("." + destination.name + "." + uuid4().hex + ".tmp"))
    try:
        con.execute(f"COPY {quoted(table)} TO ? (FORMAT PARQUET)", [str(temporary)])
        if fingerprint(con, "read_parquet(?)", [str(temporary)]) != expected:
            raise ValueError("Restored schema, row count or logical row fingerprints differ")
        if validate is not None:
            validate(temporary)
        # Same-directory hard link atomically refuses an existing destination.
        os.link(temporary, destination)
        return hashlib.sha256(destination.read_bytes()).hexdigest()
    finally:
        temporary.unlink(missing_ok=True)
