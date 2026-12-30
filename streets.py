"""Small local OSM backdrop for the regional planner. Only the viewport is served."""
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from network_data import digest

FILTERS = ["w/highway=motorway,trunk,primary,secondary,tertiary,residential,unclassified,"
           "pedestrian,living_street,footway,steps,path",
           "w/railway=rail,subway,tram", "w/waterway=river,canal"]


def features(stream):
    for line in stream:
        item = json.loads(line.lstrip(b"\x1e"))
        tags = item["properties"]
        kind = tags.get("highway") or tags.get("railway") or tags.get("waterway")
        if not kind:
            continue
        coords = item["geometry"]["coordinates"]
        xs, ys = zip(*coords)
        level = {"river": 7, "canal": 10, "motorway": 7, "trunk": 8, "rail": 9,
                 "primary": 10, "secondary": 11, "tertiary": 12, "tram": 13,
                 "subway": 10, "path": 16, "steps": 16, "footway": 16}.get(kind, 14)
        yield (min(xs), max(xs), min(ys), max(ys), level, kind, tags.get("name", ""),
               json.dumps(coords, separators=(",", ":")))


def build(work, source):
    stamp = digest(source)
    target = work / "streets.sqlite"
    if target.exists():
        with sqlite3.connect(target) as db:
            valid = db.execute("SELECT value FROM version").fetchone() == (stamp,)
        db.close()
        if valid:
            return target
    print("Подготовка локальной карты…", flush=True)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        ways = Path(tmp) / "ways.osm.pbf"
        subprocess.run(["osmium", "tags-filter", source, *FILTERS, "-o", ways], check=True)
        path = Path(tmp) / target.name
        with sqlite3.connect(path) as db:
            db.executescript("""
                PRAGMA journal_mode=OFF;
                PRAGMA synchronous=OFF;
                CREATE TABLE version(value TEXT);
                CREATE VIRTUAL TABLE streets USING rtree(id,x1,x2,y1,y2,+zoom,+kind,+name,+coords);
            """)
            db.execute("INSERT INTO version VALUES (?)", (stamp,))
            with subprocess.Popen(["osmium", "export", ways, "-f", "geojsonseq",
                                   "--geometry-types=linestring"], stdout=subprocess.PIPE) as proc:
                db.executemany("INSERT INTO streets VALUES(NULL,?,?,?,?,?,?,?,?)", features(proc.stdout))
            if proc.returncode:
                raise ValueError("Ошибка экспорта улиц")
        db.close()
        path.replace(target)
    return target


def viewport(path, body):
    west, south, east, north = body["bounds"]
    zoom = body["zoom"]
    if not (path and -180 <= west < east <= 180 and -90 <= south < north <= 90 and
            type(zoom) is int and 5 <= zoom <= 20):
        raise ValueError()
    with sqlite3.connect(path) as db:
        return [[kind, name, json.loads(coords)] for kind, name, coords in db.execute(
            "SELECT kind,name,coords FROM streets WHERE x1<=? AND x2>=? AND y1<=? "
            "AND y2>=? AND zoom<=? LIMIT 9000", (east, west, north, south, zoom))]
