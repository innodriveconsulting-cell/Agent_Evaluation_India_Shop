"""Build the local cache for the IndiaShop buyer grader (indiashop-grader@0.2.0).

Read only. Runs one SELECT per table inside a READ ONLY transaction and writes each
result to grader/cache/<name>.jsonl.gz, plus cache/manifest.json (row counts, sha256,
query text, time). grade.py works only from this cache and never touches the database.

Usage (from any folder):
    python build_cache.py
    python build_cache.py --env path/to/experiment/.env
    python build_cache.py --dsn "postgresql://..."

The connection string is taken, in this order, from: --dsn, the EXP_DATABASE_URL
environment variable, EXP_DATABASE_URL in the .env file given by --env, or the default
.env path below. Needs psycopg (v3) or psycopg2:  pip install "psycopg[binary]"
"""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
DEFAULT_ENV = HERE.parent / "experiment" / ".env"

CONFIGS = {
    "cfg-fac8639e535567d3": 1,
    "cfg-5faf44fb8cb31310": 2,
    "cfg-4e20323a0ee92349": 3,
}
CFG_LIST = ", ".join("'%s'" % c for c in CONFIGS)
EXPECTED_CATALOG_VERSION = "cv-e414031f1dda"

# name -> SQL. Each table is read exactly once. ORDER BY keeps the files deterministic.
QUERIES = {
    "x_runs": f"""
        SELECT * FROM exp_v0.x_runs
        WHERE config_id IN ({CFG_LIST})
        ORDER BY config_id, position, run_id""",
    "runs": f"""
        SELECT * FROM exp_v0.runs
        WHERE config_id IN ({CFG_LIST})
        ORDER BY config_id, position, run_id""",
    "events": f"""
        SELECT e.session_id, e.seq, e.event_id, e.invocation_id, e.turn_no, e.step_no,
               e.author, e.type, e.ts, e.payload
        FROM agent_lc_v1.events e
        WHERE e.session_id IN (
            SELECT unnest(string_to_array(x.all_session_ids, ';'))
            FROM exp_v0.x_runs x
            WHERE x.config_id IN ({CFG_LIST})
            UNION
            SELECT x.session_id FROM exp_v0.x_runs x
            WHERE x.config_id IN ({CFG_LIST}) AND x.session_id IS NOT NULL)
        ORDER BY e.session_id, e.seq""",
    "products": """
        SELECT id, title, "rating.value", "rating.count", "rating.scale_min",
               "rating.scale_max", "metadata.brand", "metadata.material",
               "metadata.product_type", "metadata.gender", "metadata.source_dataset",
               "metadata.extra"
        FROM base_schema_v0.products
        ORDER BY id""",
    "variants": """
        SELECT id, product_id, position, "price.amount", "price.currency",
               "rating.value", "rating.count"
        FROM base_schema_v0.variants
        ORDER BY product_id, position, id""",
    "product_options": """
        SELECT product_id, option_position, name, value_position,
               "values.id", "values.label"
        FROM base_schema_v0.product_options
        ORDER BY product_id, option_position, value_position""",
    "catalog_versions": """
        SELECT * FROM base_schema_v0.catalog_versions ORDER BY version_id""",
}


def read_dsn(args):
    if args.dsn:
        return args.dsn, "--dsn"
    if os.environ.get("EXP_DATABASE_URL"):
        return os.environ["EXP_DATABASE_URL"], "environment EXP_DATABASE_URL"
    env_path = Path(args.env) if args.env else DEFAULT_ENV
    if not env_path.is_file():
        sys.exit(f"No connection string: {env_path} not found. Use --env or --dsn.")
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("EXP_DATABASE_URL="):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            return value, str(env_path)
    sys.exit(f"EXP_DATABASE_URL not found in {env_path}. Use --dsn.")


def connect(dsn):
    # SQLAlchemy style prefixes are not understood by the drivers.
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://",
                   "postgresql+asyncpg://"):
        if dsn.startswith(prefix):
            dsn = "postgresql://" + dsn[len(prefix):]
    try:
        import psycopg
        return psycopg.connect(dsn), "psycopg3"
    except ImportError:
        pass
    try:
        import psycopg2
        return psycopg2.connect(dsn), "psycopg2"
    except ImportError:
        sys.exit('Install a driver first:  pip install "psycopg[binary]"')


def to_json(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value)  # Decimal and anything else


def dump(conn, name, sql):
    out = CACHE / f"{name}.jsonl.gz"
    tmp = CACHE / f"{name}.jsonl.gz.part"
    sha = hashlib.sha256()
    rows = 0
    cur = conn.cursor()
    cur.execute(sql)
    cols = [d[0] for d in cur.description]
    # mtime=0 and a fixed name keep the gzip bytes identical for identical data.
    with open(tmp, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw,
                                              mtime=0) as gz:
        while True:
            batch = cur.fetchmany(5000)
            if not batch:
                break
            for rec in batch:
                line = (json.dumps(dict(zip(cols, rec)), ensure_ascii=False,
                                   sort_keys=True, default=to_json) + "\n"
                        ).encode("utf-8")
                sha.update(line)
                gz.write(line)
                rows += 1
    cur.close()
    os.replace(tmp, out)
    print(f"  {name}: {rows} rows -> {out.name}")
    return {"file": out.name, "rows": rows, "sha256_uncompressed": sha.hexdigest(),
            "columns": cols, "sql": " ".join(sql.split())}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--env", help="path to the .env file holding EXP_DATABASE_URL")
    ap.add_argument("--dsn", help="Postgres connection string")
    ap.add_argument("--force", action="store_true",
                    help="rebuild even if cache/manifest.json exists")
    args = ap.parse_args()

    manifest_path = CACHE / "manifest.json"
    if manifest_path.exists() and not args.force:
        sys.exit("cache/manifest.json already exists. The cache is built once; "
                 "use --force to rebuild.")
    CACHE.mkdir(exist_ok=True)

    dsn, source = read_dsn(args)
    conn, driver = connect(dsn)
    print(f"Connected with {driver} (connection string from {source}).")
    cur = conn.cursor()
    cur.execute("SET TRANSACTION READ ONLY")  # first statement of the transaction
    cur.execute("SELECT current_database(), now()")
    database, server_time = cur.fetchone()
    cur.close()

    tables = {}
    for name, sql in QUERIES.items():
        tables[name] = dump(conn, name, sql)
    conn.rollback()
    conn.close()

    problems = []
    if tables["x_runs"]["rows"] != tables["runs"]["rows"]:
        problems.append("x_runs and runs row counts differ")
    with gzip.open(CACHE / "catalog_versions.jsonl.gz", "rt", encoding="utf-8") as f:
        versions = [json.loads(line)["version_id"] for line in f]
    if versions != [EXPECTED_CATALOG_VERSION]:
        problems.append(f"catalogue versions are {versions}, expected "
                        f"[{EXPECTED_CATALOG_VERSION}]")

    manifest = {
        "grader": "indiashop-grader@0.2.0",
        "built_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "server_time": to_json(server_time),
        "database": database,
        "driver": driver,
        "configs": CONFIGS,
        "catalog_versions": versions,
        "tables": tables,
        "problems": problems,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Wrote {manifest_path}")
    if problems:
        print("PROBLEMS:")
        for p in problems:
            print("  " + p)
        sys.exit(1)
    print("Cache complete.")


if __name__ == "__main__":
    main()
