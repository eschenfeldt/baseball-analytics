#!/usr/bin/env python

"""Import Retrosheet CSV files into Postgres.

This script checks per-file SHA256 checksums and only re-imports CSV files
when they change (or when --force is used). For simplicity the import will
drop and recreate the destination table when the source CSV changes.

Tables are named with a `retro_` prefix, e.g. `allplayers.csv` -> `retro_allplayers`.
"""

__author__ = 'Patrick Eschenfeldt'

import os
import sys
import argparse
import json
import hashlib
from pathlib import Path
import logging

import pandas as pd
from sqlalchemy import create_engine, inspect, text

import data_helper as dh

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


def get_parser():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument('--data-dir', default='../data', help='base baseball data directory')
    p.add_argument('--db-host', default=os.environ.get('DB_HOST', 'localhost'))
    p.add_argument('--db-port', default=os.environ.get('DB_PORT', '5432'))
    p.add_argument('--db-user', default=os.environ.get('DB_USER', 'postgres'))
    p.add_argument('--db-pass', default=os.environ.get('DB_PASS', 'postgres'))
    p.add_argument('--force', action='store_true', help='force re-import even if unchanged')
    p.add_argument('--files', help='comma-separated subset of csv base filenames to import (no extension)')
    return p


def sha256_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            h.update(chunk)
    return h.hexdigest()


def copy_csv_to_table(engine, table_name: str, csv_path: Path):
    """Create table (if needed) and bulk load CSV into it using COPY.

    This function assumes the table already has been created with the correct
    schema (we create it using an empty dataframe when necessary).
    """
    logger.info(f'Loading {csv_path.name} into {table_name} ...')

    # Use raw connection and COPY for speed
    raw_conn = engine.raw_connection()
    try:
        cur = raw_conn.cursor()
        with csv_path.open('r', encoding='utf-8') as f:
            sql = f'COPY {table_name} FROM STDIN WITH CSV HEADER'
            cur.copy_expert(sql, f)
        raw_conn.commit()
    finally:
        try:
            cur.close()
        except Exception:
            pass
        try:
            raw_conn.close()
        except Exception:
            pass


def create_table_from_sample(engine, table_name: str, sample_df: pd.DataFrame):
    # Optimize dtypes similar to other scripts
    dh.optimize_df_dtypes(sample_df)
    db_dtypes = dh.optimize_db_dtypes(sample_df)

    # create empty table with correct column names and types
    sample_df.head(0).to_sql(table_name, engine, index=False, dtype=db_dtypes, if_exists='replace')


def create_table_if_missing(engine, table_name: str, sample_df: pd.DataFrame, pk=None):
    inspector = inspect(engine)
    if inspector.has_table(table_name):
        return False

    create_table_from_sample(engine, table_name, sample_df)
    # add primary key if provided
    if pk:
        pk_quoted = ', '.join([f'"{c}"' for c in pk])
        try:
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE "{table_name}" ADD PRIMARY KEY ({pk_quoted})'))
        except Exception:
            logger.exception(f'Failed to add primary key to {table_name}; continuing without PK')
    return True


def main():
    parser = get_parser()
    args = parser.parse_args()

    # logging to stdout
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    logger.addHandler(sh)

    data_dir = Path(args.data_dir)
    csv_dir = (data_dir / 'retrosheet/raw/csv').resolve()
    if not csv_dir.exists():
        logger.error(f'CSV directory not found: {csv_dir}')
        sys.exit(1)

    meta_file = csv_dir / '.import_meta.json'
    try:
        meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
    except Exception:
        meta = {}

    # choose files
    requested = None
    if args.files:
        requested = {name.strip() for name in args.files.split(',') if name.strip()}

    # candidate csv filenames in directory
    candidates = [p for p in csv_dir.glob('*.csv') if p.is_file()]

    # mapping base filename without extension -> path
    files_map = {p.stem: p for p in candidates}

    # restrict to requested subset if provided
    if requested:
        files_map = {k: v for k, v in files_map.items() if k in requested}

    if not files_map:
        logger.info('No CSV files found to import')
        return

    # build DB engine
    connect_str = f'postgresql://{args.db_user}:{args.db_pass}@{args.db_host}:{args.db_port}/baseball'
    engine = create_engine(connect_str)

    # known primary keys
    primary_keys = {
        'allplayers': ['id'],
        'batting': ['gid', 'id'],
        'discreps': ['id'],
        'ejections': ['gameid', 'ejectee'],
        'fielding': ['gid', 'id'],
        'gameinfo': ['gid'],
        'pitching': ['gid', 'id'],
        'teamstats': ['gid', 'team'],
        'plays': ['gid', 'pn']
    }

    # skip very large files that shouldn't be imported yet
    skip_files = {'plays'}

    # process each file
    for base, path in sorted(files_map.items()):
        if base in skip_files:
            logger.info(f'Skipping large or unsupported file: {base}')
            continue
        logger.info(f'Checking {path.name} ...')
        try:
            current_sha = sha256_of_file(path)
        except Exception as e:
            logger.error(f'Failed to hash {path}: {e}')
            continue

        previous_sha = meta.get(base)
        if not args.force and previous_sha == current_sha:
            logger.info(f'No change detected for {path.name}; skipping')
            continue

        # load a small sample to infer schema
        try:
            sample = pd.read_csv(path, nrows=200)
        except Exception as e:
            logger.error(f'Failed to read sample from {path}: {e}')
            continue

        table_name = f'retro_{base}'
        # create table if missing (do not overwrite existing)
        pk = primary_keys.get(base)
        try:
            created = create_table_if_missing(engine, table_name, sample, pk=pk)
        except Exception as e:
            logger.error(f'Failed to ensure table {table_name}: {e}')
            continue

        # If table was just created, do a straightforward copy
        if created:
            try:
                copy_csv_to_table(engine, table_name, path)
                rows_loaded = engine.execute(text(f'SELECT COUNT(*) FROM "{table_name}"')).fetchone()[0]
                logger.info(f'Created and loaded {rows_loaded} rows into {table_name}')
            except Exception as e:
                logger.error(f'Failed to load {path.name} into {table_name}: {e}')
                continue
        else:
            # Table exists: perform staging and merge/upsert (if PK provided) or replace
            raw_conn = engine.raw_connection()
            cur = None
            try:
                cur = raw_conn.cursor()
                # create temporary staging table like target
                cur.execute(f'CREATE TEMP TABLE staging (LIKE "{table_name}" INCLUDING ALL)')
                # copy csv into staging
                with path.open('r', encoding='utf-8') as f:
                    cur.copy_expert('COPY staging FROM STDIN WITH CSV HEADER', f)

                if pk:
                    # perform upsert from staging into target using ON CONFLICT
                    cols = [c for c in sample.columns]
                    cols_quoted = ', '.join([f'"{c}"' for c in cols])
                    pk_quoted = ', '.join([f'"{c}"' for c in pk])
                    non_pk = [c for c in cols if c not in pk]
                    if non_pk:
                        updates = ', '.join([f'"{c}" = EXCLUDED."{c}"' for c in non_pk])
                    else:
                        updates = ''

                    # count staging rows
                    cur.execute('SELECT COUNT(*) FROM staging')
                    staging_count = cur.fetchone()[0]

                    if updates:
                        upsert_sql = f'INSERT INTO "{table_name}" ({cols_quoted}) SELECT {cols_quoted} FROM staging ON CONFLICT ({pk_quoted}) DO UPDATE SET {updates}'
                    else:
                        upsert_sql = f'INSERT INTO "{table_name}" ({cols_quoted}) SELECT {cols_quoted} FROM staging ON CONFLICT ({pk_quoted}) DO NOTHING'

                    cur.execute(upsert_sql)
                    raw_conn.commit()

                    # report counts
                    target_count = engine.execute(text(f'SELECT COUNT(*) FROM "{table_name}"')).fetchone()[0]
                    logger.info(f'Processed {staging_count} staging rows; target {table_name} now has {target_count} rows (pk={pk})')
                else:
                    # no PK: replace table atomically
                    # get count before and after for logging
                    before = engine.execute(text(f'SELECT COUNT(*) FROM "{table_name}"')).fetchone()[0]
                    cur.execute(f'TRUNCATE "{table_name}"')
                    cur.execute(f'INSERT INTO "{table_name}" SELECT * FROM staging')
                    raw_conn.commit()
                    after = engine.execute(text(f'SELECT COUNT(*) FROM "{table_name}"')).fetchone()[0]
                    logger.info(f'Replaced {table_name}: {before} -> {after} rows')
            except Exception as e:
                logger.exception(f'Failed during staging/upsert for {table_name}: {e}')
                try:
                    raw_conn.rollback()
                except Exception:
                    pass
            finally:
                if cur:
                    try:
                        cur.close()
                    except Exception:
                        pass
                try:
                    raw_conn.close()
                except Exception:
                    pass

        # update meta only on successful load/merge
        meta[base] = current_sha
        try:
            meta_file.write_text(json.dumps(meta, indent=2))
        except Exception:
            logger.debug('Failed to update import meta file')

    logger.info('All done')


if __name__ == '__main__':
    main()
