"""Local Moscow routing assets. No timetable or street data is redistributed."""
import csv
from datetime import datetime
import io
import json
from pathlib import Path
import re
import tarfile
import tempfile
import urllib.request
import zipfile

from network_data import download

RELEASE = "https://api.github.com/repos/rangelovd/bustime-gtfs/releases/latest"
ASSET = "bustime_ru_moscow_gtfs.zip"
CITY = "https://download.bbbike.org/osm/bbbike/Moscow/Moscow.osm.pbf"
LEAFLET = "https://registry.npmjs.org/leaflet/-/leaflet-1.9.4.tgz"
LEAFLET_SHA = "84c65a256e50657896f54c33bd857b6849ebe94c817803be818bf32a3dde0b77"


def leaflet(work):
    library = download(LEAFLET, work / "leaflet-1.9.4.tgz", LEAFLET_SHA)
    with tarfile.open(library) as tar:
        for name in ("dist/leaflet.js", "dist/leaflet.css", "LICENSE"):
            (work / Path(name).name).write_bytes(tar.extractfile("package/" + name).read())


def city_map(work, refresh):
    target = work / "moscow.osm.pbf"
    if refresh or not target.exists():
        print("Загрузка карты OpenStreetMap…", flush=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            path = Path(tmp) / target.name
            with urllib.request.urlopen(CITY, timeout=120) as src, path.open("wb") as out:
                while chunk := src.read(1024 * 1024):
                    out.write(chunk)
                    if out.tell() > 512 * 1024**2:
                        raise ValueError("Слишком большой файл карты")
                if src.headers.get("Content-Length") and int(src.headers["Content-Length"]) != out.tell():
                    raise ValueError("Неполная загрузка карты")
            with path.open("rb") as f:
                if b"OSMHeader" not in f.read(128):
                    raise ValueError("Ожидалась карта OSM PBF")
            path.replace(target)
    return target


def rows(z, name):
    with z.open(name + ".txt") as raw:
        yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"))


def regionalize(source, target):
    """Filter the Europe/Moscow export, preserving complete trips at the edges."""
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED,
                                                       compresslevel=1) as out:
        if sum(x.file_size for x in src.infolist()) > 4 * 1024**3:
            raise ValueError("Превышен размер GTFS")
        info = next(rows(src, "feed_info"))
        if not info["feed_publisher_name"].startswith("Bustime"):
            raise ValueError("Неизвестный формат выгрузки")
        stops = {s["stop_id"]: s for s in rows(src, "stops")}
        nearby = {k.encode() for k, s in stops.items()
                  if 54.2 <= float(s["stop_lat"]) <= 57 and 35.1 <= float(s["stop_lon"]) <= 40.3}
        # Bustime duplicates a route in several city partitions. Prefer Moscow (17).
        owners = {}
        for r in rows(src, "trips"):
            key = r["route_id"]
            city, route = key.split("_", 1)
            if city == "17" or route not in owners:
                owners[route] = key
        chosen = set(owners.values())
        trips = {t["trip_id"].encode(): t for t in rows(src, "trips") if t["route_id"] in chosen}
        selected, used = [], set()
        # This specific producer emits unquoted ASCII IDs and contiguous stop sequences.
        with src.open("stop_times.txt") as stream, out.open("stop_times.txt", "w") as dest:
            header = next(stream)
            if header.strip() != b"trip_id,arrival_time,departure_time,stop_id,stop_sequence":
                raise ValueError("Изменился формат stop_times")
            dest.write(header)
            previous, group, ids = None, [], []

            def flush():
                if len(group) > 1 and sum(s in nearby for s in ids) >= 2:
                    dest.write(b"".join(group))
                    selected.append(trips.pop(previous))
                    used.update(ids)

            for line in stream:
                tid = line.partition(b",")[0]
                if previous != tid:
                    flush()
                    previous, group, ids = tid, [], []
                if tid in trips:
                    group.append(line)
                    ids.append(line.split(b",")[3])
            flush()
        if not selected:
            raise ValueError("Нет рейсов в регионе")
        routes = {t["route_id"] for t in selected}
        services = {t["service_id"] for t in selected}
        lines = [r for r in rows(src, "routes") if r["route_id"] in routes]
        agencies = {r["agency_id"] for r in lines}
        shapes = {t["shape_id"].encode() for t in selected if t["shape_id"]}
        with src.open("shapes.txt") as stream, out.open("shapes.txt", "w") as dest:
            dest.write(next(stream))
            for line in stream:
                if line.partition(b",")[0] in shapes:
                    dest.write(line)
        for name, records in [
            ("agency", [a for a in rows(src, "agency") if a["agency_id"] in agencies]),
            ("routes", lines), ("trips", selected),
            ("calendar", [r for r in rows(src, "calendar") if r["service_id"] in services]),
            ("stops", [stops[s.decode()] for s in sorted(used)]), ("feed_info", [info])
        ]:
            with out.open(name + ".txt", "w") as raw, io.TextIOWrapper(raw, encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=records[0].keys())
                writer.writeheader()
                writer.writerows(records)


def regional_feed(work, refresh):
    dest = work / "regional.zip"
    if refresh or not dest.exists():
        with urllib.request.urlopen(RELEASE, timeout=30) as f:
            release = json.load(f)
        asset = next((a for a in release["assets"] if a["name"] == ASSET), None)
        if not asset or not re.fullmatch("sha256:[0-9a-f]{64}", asset.get("digest") or ""):
            raise ValueError("Не удалось проверить версию Bustime")
        url = asset["browser_download_url"]
        if not url.startswith("https://github.com/rangelovd/bustime-gtfs/releases/download/"):
            raise ValueError("Неизвестный источник")
        source = download(url, work / ASSET, asset["digest"][7:])
        print("Отбор региональных рейсов…", flush=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            path = Path(tmp) / dest.name
            regionalize(source, path)
            path.replace(dest)
    with zipfile.ZipFile(dest) as z:
        info = next(rows(z, "feed_info"))
    return dest, [datetime.strptime(info[k], "%Y%m%d").date()
                  for k in ("feed_start_date", "feed_end_date")]


def oblast_map(work, refresh):
    import shutil
    import subprocess
    target = work / "oblast.osm.pbf"
    if refresh or not target.exists():
        tool = shutil.which("osmium")
        if not tool:
            raise ValueError("Для --oblast нужен osmium-tool в PATH или готовый файл через --osm")
        print("Загрузка данных ЦФО и извлечение карты региона…", flush=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            full = Path(tmp) / "central.osm.pbf"
            url = "https://download.geofabrik.de/russia/central-fed-district-latest.osm.pbf"
            with urllib.request.urlopen(url, timeout=180) as src, full.open("wb") as out:
                shutil.copyfileobj(src, out)
            path = Path(tmp) / target.name
            subprocess.run([tool, "extract", "-b", "35.1,54.2,40.3,57.0", full,
                            "-o", path, "-s", "complete_ways"], check=True)
            path.replace(target)
    return target
