"""Local facility applications stored with the gateway's durable agency records."""
import sqlite3
import json
from contextlib import closing
from pathlib import Path

from scripts.hyderabad_demo import FACILITIES, FacilitySeed

SCHEMA = """
CREATE TABLE IF NOT EXISTS facility_applications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  agency_id TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  area TEXT NOT NULL,
  road TEXT NOT NULL,
  latitude REAL NOT NULL,
  longitude REAL NOT NULL,
  rate REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  parking_id TEXT UNIQUE
)
"""


def configured_facilities(database):
    if not Path(database).exists():
        return FACILITIES
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        rows = []
        for table, condition in (
            ('facility_applications', "status='APPROVED'"),
            ('agency_facility_drafts', 'parking_id IS NOT NULL'),
        ):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                rows.extend(db.execute(f'SELECT * FROM {table} WHERE {condition} ORDER BY id'))
        return FACILITIES + tuple(
            FacilitySeed(row['parking_id'], 8100 + int(row['parking_id'][-3:]),
                         row['name'], row['area'], row['road'], row['latitude'], row['longitude'],
                         '00:00', '24:00', (), row['rate'], 0, facility_address(row))
            for row in rows
        )



DRAFT_SCHEMA = """
CREATE TABLE IF NOT EXISTS agency_facility_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  agency_id TEXT NOT NULL REFERENCES agencies(agency_id),
  name TEXT NOT NULL COLLATE NOCASE,
  area TEXT NOT NULL,
  road TEXT NOT NULL COLLATE NOCASE,
  latitude REAL NOT NULL,
  longitude REAL NOT NULL,
  rate REAL NOT NULL,
  details TEXT NOT NULL,
  parking_id TEXT UNIQUE,
  UNIQUE(agency_id, name, road)
)
"""

def facility_address(row):
    if 'details' not in row.keys():
        return None
    details = json.loads(row['details'])
    return f"{row['road']}, {row['area']}, {details['city']} {details['postal_code']}"
