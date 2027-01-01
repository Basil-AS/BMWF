"""Local Moscow routing assets. No timetable or street data is redistributed."""
import csv
from datetime import datetime
import http.client
import io
import json
from pathlib import Path
import re
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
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


CENTRAL = "https://download.geofabrik.de/russia/central-fed-district-latest.osm.pbf"
MIB = 1024**2
ATTEMPTS = 5


class MapError(RuntimeError):
    """The map could not be downloaded or verified."""


def validator(headers):
    tag = headers.get("ETag", "")
    if tag.startswith('"') and tag.endswith('"'):
        return tag
    return headers.get("Last-Modified", "")


def check_pbf(path):
    with path.open("rb") as stream:
        if b"OSMHeader" not in stream.read(128):
            raise MapError("Получен файл другого формата. Нужна карта .osm.pbf.")




def _meta_path(target):
    return target.with_name(target.name + ".meta.json")


def _read_meta(target):
    mp = _meta_path(target)
    if mp.is_file():
        try:
            return json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def _write_meta(target, url, headers):
    meta = {
        "url": url,
        "etag": (headers.get("ETag") or "").strip(),
        "last_modified": (headers.get("Last-Modified") or "").strip(),
        "content_length": (headers.get("Content-Length") or "").strip(),
    }
    try:
        _meta_path(target).write_text(json.dumps(meta), encoding="utf-8")
    except OSError:
        pass


def remote_unchanged(url, target):
    """Return True if target exists and remote ETag/Last-Modified matches cached metadata."""
    if not target.is_file() or target.stat().st_size == 0:
        return False
    meta = _read_meta(target)
    if not meta or meta.get("url") != url:
        return False
    if not (meta.get("etag") or meta.get("last_modified")):
        return False
    headers = {"User-Agent": "BMWF/4.3 (conditional check)"}
    if meta.get("etag"):
        headers["If-None-Match"] = meta["etag"]
    if meta.get("last_modified"):
        headers["If-Modified-Since"] = meta["last_modified"]
    req = urllib.request.Request(url, headers=headers, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status == 304:
                return True
            r_etag = (resp.headers.get("ETag") or "").strip()
            r_lm = (resp.headers.get("Last-Modified") or "").strip()
            if r_etag and meta.get("etag") and r_etag == meta["etag"]:
                return True
            if r_lm and meta.get("last_modified") and r_lm == meta["last_modified"]:
                return True
            return False
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code == 304
    except OSError:
        return False


def fetch_map(url, target, maximum):
    """Resume only the same HTTP representation. Keep the last working map until success."""
    part = target.with_name(target.name + ".part")
    state = target.with_name(target.name + ".part.json")

    def reset():
        state.unlink(missing_ok=True)
        part.unlink(missing_ok=True)

    def transfer():
        offset, prior = 0, {}
        if part.exists() and state.exists():
            try:
                prior = json.loads(state.read_text(encoding="utf-8"))
            except ValueError:
                prior = {}
            if isinstance(prior, dict) and prior.get("url") == url and prior.get("validator"):
                offset = part.stat().st_size
                if offset > maximum:
                    offset = 0
        headers = {"Accept-Encoding": "identity", "User-Agent": "BMWF/4.2 (OSM regional map)"}
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": prior["validator"]})
            print(f"Запрашиваю продолжение с {offset/MIB:.1f} МиБ…", flush=True)
        else:
            print(f"Соединение с {urllib.parse.urlsplit(url).hostname}…", flush=True)
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=60) as response:
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise MapError("Неожиданное кодирование файла карты.")
            token = validator(response.headers)
            length = response.headers.get("Content-Length")
            length = int(length) if length and length.isdecimal() else None
            if response.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or not offset:
                    reset()
                    raise ConnectionError("Некорректный диапазон ответа")
                start, end, total = map(int, match.groups())
                if (start != offset or end < start or end >= total or
                        (length is not None and end-start+1 != length) or
                        (prior.get("size") is not None and total != prior["size"]) or
                        (token and token != prior["validator"])):
                    reset()
                    raise ConnectionError("Версия или размер карты изменились")
                expected_end = end + 1
            elif response.status == 200:
                if offset:
                    print("Сервер вернул полную карту. Загрузка с начала.", flush=True)
                offset, total, expected_end = 0, length, length
                reset()
                state.write_text(json.dumps(dict(url=url, validator=token, size=total)), encoding="utf-8")
            else:
                raise MapError(f"Неожиданный ответ сервера карты HTTP {response.status}.")
            if total is not None and not 0 < total <= maximum:
                reset()
                raise MapError("Недопустимый размер карты.")
            if total is None and not response.chunked:
                raise MapError("Сервер не сообщил размер карты и границы передачи.")
            since = time.monotonic()
            last = since - 5
            size = offset
            with part.open("ab" if offset else "wb") as out:
                while data := response.read1(256 * 1024):
                    size += len(data)
                    if size > maximum or (expected_end is not None and size > expected_end):
                        raise MapError("Размер загрузки превысил ожидаемый.")
                    out.write(data)
                    now = time.monotonic()
                    if now-last >= 3 or size == total:
                        suffix = f" из {total/MIB:.1f} МиБ ({100*size/total:.1f}%)" if total else " МиБ"
                        speed = (size-offset)/MIB/max(now-since, 0.1)
                        print(f"Карта · {size/MIB:.1f}{suffix} · {speed:.1f} МиБ/с", flush=True)
                        last = now
            if total is not None and size != total:
                raise ConnectionError(f"Получено {size} из {total} байт")
        check_pbf(part)
        part.replace(target)
        _write_meta(target, url, response.headers)
        state.unlink(missing_ok=True)

    for attempt in range(1, ATTEMPTS + 1):
        try:
            transfer()
            return target
        except MapError:
            reset()
            raise
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
                if exc.code == 416:
                    reset()
                elif exc.code not in (408, 429, 500, 502, 503, 504):
                    raise MapError(f"Загрузка карты отклонена (HTTP {exc.code}). "
                                   "Проверьте доступ к источнику или задайте --osm.") from exc
            reason = "нет данных в течение 60 с" if isinstance(exc, TimeoutError) else str(exc)
            if attempt == ATTEMPTS:
                raise MapError(f"Не удалось загрузить карту за {ATTEMPTS} попыток ({reason}). "
                               "Запустите ту же команду для продолжения или задайте --osm с готовой картой.") from exc
            delay = 2 ** attempt
            print(f"Загрузка карты прервалась ({reason}). Повтор {attempt+1}/{ATTEMPTS} через {delay} с.",
                  flush=True)
            time.sleep(delay)


def city_map(work, refresh):
    target = work / "moscow.osm.pbf"
    if not target.exists() or (refresh and not remote_unchanged(CITY, target)):
        fetch_map(CITY, target, 512 * MIB)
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


def oblast_map(work, refresh, source=None):
    import shutil
    import subprocess
    target = work / "oblast.osm.pbf"
    if source or not target.exists() or (refresh and not remote_unchanged(CENTRAL, target)):
        tool = shutil.which("osmium")
        if not tool:
            raise ValueError("Для --oblast нужен osmium-tool в PATH или готовый файл через --osm")
        full = source or work / "geofabrik-download.osm.pbf"
        if source:
            if source.resolve() == target.resolve():
                raise MapError("Для готовой карты области используйте --osm.")
        elif refresh or not full.exists():
            print("Загрузка карты ЦФО…", flush=True)
            fetch_map(CENTRAL, full, 4096 * MIB)
        check_pbf(full)
        print("Извлечение Москвы и области через osmium…", flush=True)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            path = Path(tmp) / target.name
            try:
                subprocess.run([tool, "extract", "-b", "35.1,54.2,40.3,57.0", full,
                                "-o", path, "-s", "complete_ways"], check=True)
                check_pbf(path)
            except (subprocess.CalledProcessError, MapError) as exc:
                hint = "Проверьте исходный PBF." if source else "Для повторной загрузки используйте --refresh."
                raise MapError(f"Не удалось извлечь регион. Проверьте место на диске. {hint}") from exc
            path.replace(target)
            if not source and _meta_path(full).is_file():
                _meta_path(target).write_text(_meta_path(full).read_text(encoding="utf-8"), encoding="utf-8")
        if not source:
            full.unlink(missing_ok=True)
            _meta_path(full).unlink(missing_ok=True)
    return target
