#!/usr/bin/env python

"""Download and Unzip Retrosheet CSV downloads to {data_dir}/retrosheet/raw/csv

Will not download data if it has already been downloaded.
"""

__author__ = 'Patrick Eschenfeldt'

import os
import argparse
import requests
from pathlib import Path
import zipfile
import logging
import sys
import hashlib
import tempfile
import shutil

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


def get_parser():
    """Args Description"""

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)

    parser.add_argument("--data-dir", type=str, help="baseball data directory", default='../data')
    parser.add_argument("-v", "--verbose", help="verbose output", action="store_true")
    parser.add_argument("--log", dest="log_level", choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
                        help="Set the logging level")
    parser.add_argument("--force", help="force re-download and re-extract even if unchanged", action='store_true')
    parser.add_argument("--exclude", type=str,
                        help="comma-separated list of filenames to exclude when extracting the zip (basenames)",
                        default='plays.csv')

    return parser


def mk_dirs(data_dir):
    """Make data directories"""
    p_retrosheet_raw_csv = data_dir / 'retrosheet/raw/csv'
    p_retrosheet_wrangled = data_dir / 'retrosheet/wrangled'

    p_retrosheet_raw_csv.mkdir(parents=True, exist_ok=True)
    p_retrosheet_wrangled.mkdir(parents=True, exist_ok=True)


def download_data(raw_csv_dir, force=False, exclude=None):
    """download and unzip retrosheet csvdownloads.zip

    Uses conditional HTTP requests (ETag / Last-Modified) and SHA256 checksum to
    avoid unnecessary downloads and extractions. If `force` is True, the file
    will be re-downloaded and re-extracted regardless of metadata.
    """

    os.chdir(raw_csv_dir)

    zip_filename = 'csvdownloads.zip'
    url = 'https://www.retrosheet.org/downloads/csvdownloads.zip'

    meta_path = Path(zip_filename + '.meta')
    # load previous ETag / Last-Modified / SHA256 if available
    stored_etag = None
    stored_last_modified = None
    stored_sha256 = None
    if meta_path.exists():
        try:
            with meta_path.open('r') as m:
                for line in m:
                    if line.startswith('ETag:'):
                        stored_etag = line.split(':', 1)[1].strip()
                    elif line.startswith('Last-Modified:'):
                        stored_last_modified = line.split(':', 1)[1].strip()
                    elif line.startswith('SHA256:'):
                        stored_sha256 = line.split(':', 1)[1].strip()
        except Exception:
            logger.debug('Could not read meta file; will attempt fresh download')

    headers = {}
    if not force:
        if stored_etag:
            headers['If-None-Match'] = stored_etag
        if stored_last_modified:
            headers['If-Modified-Since'] = stored_last_modified

    logger.info('Checking for updated Retrosheet CSV downloads ...')

    # Use conditional GET; stream to avoid loading large content in memory.
    resp = requests.get(url, headers=headers, stream=True)

    if resp.status_code == 304 and not force:
        logger.info('CSV downloads have not changed since last download (304); skipping')
        return

    resp.raise_for_status()

    # Stream download to a temporary file while calculating SHA256
    logger.info('Downloading Retrosheet CSV files ...')
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
            hasher = hashlib.sha256()
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    tmp.write(chunk)
                    hasher.update(chunk)

        new_sha256 = hasher.hexdigest()

        # If checksum matches stored one and not forced, skip extraction
        if stored_sha256 and new_sha256 == stored_sha256 and not force:
            logger.info('Downloaded archive checksum matches stored checksum; skipping extract')
            try:
                tmp_path.unlink()
            except Exception:
                pass
            return

        # Move temp file into place (overwrite existing zip)
        try:
            shutil.move(str(tmp_path), zip_filename)
        except Exception:
            logger.exception('Failed to move downloaded zip into place')

        # Persist metadata for future conditional requests
        try:
            new_etag = resp.headers.get('ETag')
            new_last_modified = resp.headers.get('Last-Modified')
            with meta_path.open('w') as m:
                if new_etag:
                    m.write(f'ETag: {new_etag}\n')
                if new_last_modified:
                    m.write(f'Last-Modified: {new_last_modified}\n')
                m.write(f'SHA256: {new_sha256}\n')
        except Exception:
            logger.debug('Failed to write meta file; continuing')

        # unzip it into the csv directory, optionally excluding some basenames
        try:
            exclude_set = set()
            if exclude:
                exclude_set = {e.strip().lower() for e in exclude.split(',') if e.strip()}

            with zipfile.ZipFile(zip_filename, 'r') as zip_ref:
                for member in zip_ref.infolist():
                    name = Path(member.filename).name.lower()
                    if name in exclude_set:
                        logger.info(f'Skipping extraction of {member.filename}')
                        continue
                    # extract the member into current directory (raw_csv_dir)
                    zip_ref.extract(member, '.')
        except zipfile.BadZipFile:
            logger.error('Downloaded file is not a valid zip archive')
    finally:
        # ensure temp file removed in case of early exit
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def main():
    """Download Retrosheet CSV files
    """
    parser = get_parser()
    args = parser.parse_args()

    if args.log_level:
        fh = logging.FileHandler('download.log')
        formatter = logging.Formatter('%(asctime)s:%(name)s:%(levelname)s: %(message)s')
        fh.setFormatter(formatter)
        fh.setLevel(args.log_level)
        logger.addHandler(fh)

    if args.verbose:
        # send INFO level logging to stdout
        sh = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter('%(asctime)s:%(name)s:%(levelname)s: %(message)s')
        sh.setFormatter(formatter)
        sh.setLevel(logging.INFO)
        logger.addHandler(sh)

    data_dir = Path(args.data_dir)
    mk_dirs(data_dir)

    raw_csv_dir = (data_dir / 'retrosheet/raw/csv').resolve()
    download_data(raw_csv_dir, force=args.force, exclude=args.exclude)


if __name__ == '__main__':
    main()
