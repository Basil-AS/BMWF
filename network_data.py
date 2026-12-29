"""Input data and pinned local MOTIS runtime. No remote calls at query time."""
import csv
import hashlib
import io
import os
import platform
import shutil
import stat
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

VERSION = "2.11.4"
ASSETS = {
    ("Linux", "x86_64"): ("linux-amd64.tar.bz2", "b521bb29c961a3b994ff4dac663778ba64fee7b4cfaf3f2b20ff1d5e1d15e0dc"),
    ("Linux", "aarch64"): ("linux-arm64.tar.bz2", "76f41df5bb4db14ccd163dad0a23dd85bebbb9f21a9736834e9b3d4201080f3b"),
    ("Darwin", "arm64"): ("macos-arm64.tar.bz2", "02753c7e6487beaede33b7ea1b37e6349cb5387de8be8c35be7137d55c7da9d7"),
    ("Windows", "AMD64"): ("windows.zip", "5617760d47c1828f11a45bc9d034d719dd1dded1e1ac694fd14a3cf757450ad0"),
}
SNAPSHOT = "https://files.mobilitydatabase.org/mdb-3226/mdb-3226-202606301640/mdb-3226-202606301640.zip"
MOSCOW_SHA = "dec3ec0ccc2efb7f1327ee6f26a0636a4a271494490e6debedcb2c1ccc579e76"


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def download(url, target, expected):
    if target.exists() and digest(target) == expected:
        return target
    print("Загрузка", target.name, flush=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        tmp = Path(out.name)
    try:
        with urllib.request.urlopen(url, timeout=90) as response, tmp.open("wb") as out:
            shutil.copyfileobj(response, out)
        if digest(tmp) != expected:
            raise ValueError("Контрольная сумма не совпадает. Файл отклонён.")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def install(folder):
    asset = ASSETS.get((platform.system(), platform.machine()))
    if not asset:
        raise ValueError("Для этой платформы укажите бинарный файл через --motis.")
    filename, expected = asset
    archive = download(f"https://github.com/motis-project/motis/releases/download/v{VERSION}/motis-{filename}",
                       folder / f"{VERSION}-{filename}", expected)
    name = "motis.exe" if os.name == "nt" else "motis"
    target = folder / name
    # Copy only the expected executable, never extract arbitrary paths or links.
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
        tmp = Path(out.name)
        if filename.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                member = next(p for p in z.namelist() if Path(p).name == name)
                with z.open(member) as src:
                    shutil.copyfileobj(src, out)
        else:
            with tarfile.open(archive, "r:bz2") as z:
                member = next(p for p in z if p.isfile() and Path(p.name).name == name)
                with z.extractfile(member) as src:
                    shutil.copyfileobj(src, out)
    tmp.chmod(stat.S_IRWXU)
    tmp.replace(target)
    return target


def demo(path):
    """A synthetic network with three lines and scheduled transfers."""
    names = ["Озёрная", "Музей", "Центр", "Академия", "Восточный парк",
             "Маяк", "Театр", "Рынок", "Сад", "Университет", "Лесная"]
    coords = [(0, 3), (2, 3), (4, 3), (6, 3), (8, 3),
              (4, 0), (4, 2), (4, 5), (1, 6), (7, 0), (7, 6)]
    lines = [("М1", 1, [0, 1, 2, 3, 4], 5, 10),
             ("Т3", 0, [5, 6, 2, 7, 8], 6, 12),
             ("А7", 3, [9, 3, 7, 10], 8, 15)]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        def table(name, header, rows):
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(header.split())
            writer.writerows(rows)
            z.writestr(name + ".txt", buf.getvalue())

        table("agency", "agency_id agency_name agency_url agency_timezone",
              [[1, "Демо", "https://example.org", "Europe/Moscow"]])
        table("stops", "stop_id stop_name stop_lat stop_lon",
              [(i, s, 40 + y / 100, 10 + x / 100) for i, (s, (x, y)) in enumerate(zip(names, coords))])
        table("routes", "route_id agency_id route_short_name route_type",
              [(i, 1, line[0], line[1]) for i, line in enumerate(lines)])
        table("calendar", "service_id monday tuesday wednesday thursday friday saturday sunday start_date end_date",
              [[1, 1, 1, 1, 1, 1, 1, 1, 20200101, 20991231]])
        trips, times = [], []
        for i, (_, _, stops, step, period) in enumerate(lines):
            for direction, route in enumerate((stops, stops[::-1])):
                for start in range(360, 1380, period):
                    trip = f"{i}-{direction}-{start}"
                    trips.append([i, 1, trip, direction, names[route[-1]]])
                    for j, stop in enumerate(route):
                        t = start + step * j
                        clock = f"{t // 60:02}:{t % 60:02}:00"
                        times.append([trip, clock, clock, stop, j + 1])
        table("trips", "route_id service_id trip_id direction_id trip_headsign", trips)
        table("stop_times", "trip_id arrival_time departure_time stop_id stop_sequence", times)
    return path


def catalog(path):
    with zipfile.ZipFile(path) as z:
        def records(name):
            with z.open(name + ".txt") as raw:
                yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"))

        zones = {r["agency_timezone"] for r in records("agency")}
        if len(zones) != 1:
            raise ValueError("Требуется GTFS с одним часовым поясом.")
        zone = ZoneInfo(zones.pop())
        modes = sorted({r["route_type"] for r in records("routes")})
        stops = {}
        for r in records("stops"):
            if r.get("location_type") not in (None, "", "0", "1"):
                continue
            lat, lon = float(r["stop_lat"]), float(r["stop_lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("Некорректные координаты остановки.")
            key = "net_" + r["stop_id"]
            if key in stops or not r["stop_id"]:
                raise ValueError("Пустой или повторяющийся stop_id.")
            stops[key] = dict(id=key, name=r["stop_name"], lat=lat, lon=lon)
        if len(stops) < 2:
            raise ValueError("В GTFS должно быть хотя бы две остановки.")
        return stops, zone, modes
