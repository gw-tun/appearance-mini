"""Initialize or update the dedicated Appearance Mini database."""
import argparse
import os
import sys

import psycopg

from src.appearance_mini.database import Database
from tools.local_postgres import prepare_supplied_dsn


def summarize(plan, *, dry_run):
    for name in plan.applied:
        print(f"Already applied: {name}")
    for name in plan.changed:
        print(f"Previously applied migration has changed: {name}", file=sys.stderr)
    for item in plan.pending:
        print(f"{'Would apply' if dry_run else 'Applied'}: {item.name}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m tools.migrate", description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get("APPEARANCE_MINI_DSN"),
                        help="Dedicated PostgreSQL connection string (or APPEARANCE_MINI_DSN).")
    parser.add_argument("--demo", action="store_true", help="Migrate the separate labeled-demo schema.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect pending migrations without writing anything.")
    parser.add_argument("--postgres-user", help="Explicitly allow administrator-assisted setup if the supplied login lacks privileges.")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("Provide --dsn or set APPEARANCE_MINI_DSN.")

    try:
        dsn = args.dsn if args.dry_run else prepare_supplied_dsn(args.dsn, args.postgres_user)
        schema = "appearance_mini_demo" if args.demo else "appearance_mini"
        database = Database(dsn, schema=schema)
        try:
            if args.dry_run:
                plan = database.migration_status()
            else:
                with database.own_instance() as plan:
                    pass
            summarize(plan, dry_run=args.dry_run)
            if plan.changed:
                return 1
            if args.dry_run:
                print(f"{len(plan.pending)} migration(s) pending for schema {schema}.")
            else:
                print(f"Appearance Mini schema {schema} is ready. {len(plan.pending)} migration(s) applied.")
            return 0
        finally:
            database.connector.close()
    except (RuntimeError, psycopg.Error, OSError, ValueError) as exc:
        # Do not print a raw connection string or a malformed URI.
        detail = exc.diag.message_primary if isinstance(exc, psycopg.Error) else str(exc)
        if isinstance(exc, psycopg.Error) and not detail:
            detail = "Could not open or migrate the database."
        print(f"Migration failed: {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
