"""Launch a local or server-mode stop-to-stop planner backed by MOTIS."""
import argparse
import contextlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
import urllib.request

from network_data import VERSION, SNAPSHOT, MOSCOW_SHA, catalog, demo, digest, download, install
from planner import Planner, RoutingError
from region import MapError, regional_feed, leaflet, city_map, oblast_map
import streets
import venues

ROOT = Path(__file__).resolve().parent
APP_VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").is_file() else "dev"
LOCAL = str(ipaddress.IPv4Address(socket.INADDR_LOOPBACK))
DAYS = 15
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/map.js": ("map.js", "text/javascript"),
    "/contacts.js": ("contacts.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
}


def parse_csv_set(raw):
    return frozenset(x.strip().lower() for x in (raw or "").split(",") if x.strip())


def manifest_matches(work, feed_sha, osm_sha, first_day):
    mp = work / "import-manifest.json"
    if not mp.is_file() or not (work / "data").is_dir():
        return False
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        data.get("feedSha256") == feed_sha
        and data.get("osmSha256") == osm_sha
        and data.get("firstDay") == str(first_day)
        and data.get("days") == DAYS
        and data.get("motisVersion") == VERSION
    )


def write_manifest(work, feed_sha, osm_sha, first_day):
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = {
        "appVersion": APP_VERSION,
        "motisVersion": VERSION,
        "feedSha256": feed_sha,
        "osmSha256": osm_sha,
        "firstDay": str(first_day),
        "days": DAYS,
        "builtAt": built_at,
    }
    (work / "import-manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


@contextlib.contextmanager
def router(binary, feed, work, first, street=None):
    with socket.socket() as sock:
        sock.bind((LOCAL, 0))
        port = sock.getsockname()[1]
    address = f"http://{LOCAL}:{port}"
    local = work / "network.zip"
    feed_sha = digest(feed)
    if not local.exists() or digest(local) != feed_sha:
        shutil.copyfile(feed, local)
    osm_sha = digest(street) if street else ""
    config = (
        f"server:\n  host: {LOCAL}\n  port: {port}\n"
        f"limits:\n  onetoall_max_travel_minutes: 120\n"
        f"timetable:\n  first_day: {first}\n  num_days: {DAYS}\n"
        "  datasets:\n    net:\n      path: network.zip\n"
    )
    if street:
        street_file = work / "city.osm.pbf"
        if street != street_file:
            street_file.unlink(missing_ok=True)
            try:
                os.link(street, street_file)
            except OSError:
                shutil.copyfile(street, street_file)
        config = (
            "osm: city.osm.pbf\nstreet_routing: true\ngeocoding: true\nosr_footpath: true\n"
            + config.replace("  datasets:", "  adjust_footpaths: true\n  datasets:")
        )
    (work / "config.yml").write_text(config, encoding="utf-8")
    if manifest_matches(work, feed_sha, osm_sha, first):
        print("Использую готовую базу MOTIS (импорт пропущен)…", flush=True)
        data_cfg = work / "data" / "config.yml"
        if data_cfg.is_file():
            import re as _re
            dc = data_cfg.read_text(encoding="utf-8")
            dc = _re.sub(r"(?m)^(\s*port:\s*)\d+", lambda m: m.group(1) + str(port), dc, count=1)
            data_cfg.write_text(dc, encoding="utf-8")
    else:
        print("Подготовка расписания…", flush=True)
        with (work / "import.log").open("w", encoding="utf-8") as log:
            subprocess.run([binary, "import"], cwd=work, stdout=log, stderr=log, check=True)
        write_manifest(work, feed_sha, osm_sha, first)
    proc = subprocess.Popen([binary, "server"], cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(300):
            if proc.poll() is not None:
                raise RuntimeError("Не удалось запустить MOTIS.")
            try:
                with http.open(address + "/api/v1/health", timeout=1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("MOTIS не готов.")
        yield address
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def is_valid_host(host_header, port, trusted_hosts=frozenset()):
    host = (host_header or "").strip().lower()
    if not host:
        return False
    if host in (f"localhost:{port}", f"{LOCAL}:{port}", "localhost", LOCAL):
        return True
    for allowed in trusted_hosts:
        if host == allowed or host == f"{allowed}:{port}" or host == f"{allowed}:443" or host == f"{allowed}:80":
            return True
    return False


def expected_origin(host_header, client_ip, x_forwarded_proto, trusted_proxies=frozenset()):
    scheme = "http"
    if client_ip in trusted_proxies:
        proto = (x_forwarded_proto or "").split(",")[0].strip().lower()
        if proto in ("http", "https"):
            scheme = proto
    return f"{scheme}://{host_header}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Never log user addresses, coordinates, or query parameters.
        pass

    def send(self, code, payload, kind="application/json", cache_control="no-store"):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        content_type = kind if kind.startswith("image/") else kind + "; charset=utf-8"
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
        )
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(payload)

    def valid_host(self):
        return is_valid_host(
            self.headers.get("Host"),
            self.server.server_port,
            getattr(self.server, "trusted_hosts", frozenset()),
        )

    def valid_origin(self):
        host = self.headers.get("Host") or ""
        exp = expected_origin(
            host,
            self.client_address[0],
            self.headers.get("X-Forwarded-Proto"),
            getattr(self.server, "trusted_proxies", frozenset()),
        )
        return self.headers.get("Origin", exp) == exp

    def _motis_healthy(self):
        addr = getattr(self.server, "motis_address", "")
        if not addr:
            return False
        try:
            http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with http.open(addr + "/api/v1/health", timeout=2) as resp:
                return resp.status == 200
        except OSError:
            return False

    def do_GET(self):
        if not self.valid_host():
            return self.send(403, {})
        if self.path == "/healthz":
            return self.send(200, {"ok": True, "version": APP_VERSION, "motisVersion": VERSION})
        if self.path == "/version":
            net = getattr(self.server, "network", {}) or {}
            man = getattr(self.server, "manifest", {}) or {}
            return self.send(200, {
                "version": APP_VERSION,
                "motisVersion": VERSION,
                "source": net.get("source"),
                "dates": net.get("dates", []),
                "streets": net.get("streets", False),
                "backdrop": net.get("backdrop", False),
                "builtAt": man.get("builtAt"),
            })
        if self.path == "/readyz":
            ready = hasattr(self.server, "planner") and self._motis_healthy()
            net = getattr(self.server, "network", {}) or {}
            man = getattr(self.server, "manifest", {}) or {}
            return self.send(200 if ready else 503, {
                "ready": ready,
                "version": APP_VERSION,
                "motisVersion": VERSION,
                "source": net.get("source"),
                "dates": net.get("dates", []),
                "builtAt": man.get("builtAt"),
                "feedSha256": (man.get("feedSha256") or "")[:16],
                "osmSha256": (man.get("osmSha256") or "")[:16],
            })
        if self.path == "/network":
            return self.send(200, self.server.network)
        if self.server.network.get("streets") and self.path.startswith("/tiles/"):
            tile_cache = getattr(self.server, "tile_cache", None)
            parts = self.path.split("?", 1)[0].split("/")
            if tile_cache and len(parts) == 6 and parts[5].endswith(".png"):
                style = parts[2]
                try:
                    z, x, y = int(parts[3]), int(parts[4]), int(parts[5][:-4])
                    png = tile_cache.get(style, z, x, y)
                except ValueError:
                    return self.send(404, {})
                if png:
                    return self.send(
                        200,
                        png,
                        "image/png",
                        cache_control="public, max-age=604800, stale-while-revalidate=86400",
                    )
                return self.send(503, {})
            return self.send(404, {})
        if self.server.network["streets"] and self.path in ("/leaflet.js", "/leaflet.css", "/LICENSE"):
            kind = {".js": "text/javascript", ".css": "text/css"}.get(Path(self.path).suffix, "text/plain")
            asset_root = getattr(self.server, "cache_dir", ROOT / ".bmwf")
            asset_path = asset_root / self.path[1:]
            if not asset_path.is_file():
                asset_path = getattr(self.server, "work_dir", ROOT / ".bmwf") / self.path[1:]
            return self.send(200, asset_path.read_bytes(), kind, cache_control="public, max-age=86400")
        if self.path in ASSETS:
            name, kind = ASSETS[self.path]
            return self.send(200, (ROOT / "web" / name).read_bytes(), kind)
        self.send(404, {})

    def do_POST(self):
        if (
            not self.valid_host()
            or self.path not in ("/search", "/geocode", "/viewport")
            or self.headers.get_content_type() != "application/json"
            or not self.valid_origin()
        ):
            return self.send(403, {})
        is_search = self.path == "/search"
        gate = self.server.busy if is_search else self.server.lookup
        acquired = gate.acquire(False) if is_search else gate.acquire(timeout=5.0)
        if not acquired:
            return self.send(429, {"error": "Уже идёт расчёт. Повторите через несколько секунд."})
        try:
            self.connection.settimeout(10)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 8192:
                return self.send(413, {})
            data = json.loads(self.rfile.read(size))
            if self.path == "/viewport":
                return self.send(200, streets.viewport(self.server.backdrop, data))
            method = self.server.planner.geocode if self.path == "/geocode" else self.server.planner.search
            self.send(200, method(data))
        except RoutingError as exc:
            self.send(502, {"error": str(exc), "status": exc.status, "statusText": exc.status_text})
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            self.send(400, {"error": "Проверьте остановки, период, ограничения и время возвращения."})
        finally:
            gate.release()


def prepare_dataset(args, work, cache):
    binary = args.motis.resolve() if args.motis else install(cache)
    if subprocess.check_output([binary, "--version"], text=True).strip().lstrip("v") != VERSION:
        raise ValueError(f"Используйте MOTIS {VERSION}")
    street = args.osm.resolve() if args.osm else None
    dates = None
    refresh_feed = args.refresh or args.refresh_feed
    refresh_map = args.refresh or args.refresh_map
    if args.gtfs:
        feed, source = args.gtfs.resolve(), "local"
    elif args.moscow or args.oblast:
        feed, dates = regional_feed(cache, refresh_feed)
        source = "bustime"
        if not street:
            if args.oblast:
                full = args.central_pbf.resolve() if args.central_pbf else None
                street = oblast_map(cache, refresh_map, full)
            else:
                street = city_map(cache, refresh_map)
    elif args.archive:
        feed, source = download(SNAPSHOT, cache / "mdb-3226.zip", MOSCOW_SHA), "moscow"
    else:
        feed, source = demo(cache / "demo.zip"), "demo"
    if digest(feed) == MOSCOW_SHA:
        source = "moscow"
    stops, zone, modes = catalog(feed)
    today = datetime.now(zone).date()
    first = today - timedelta(days=1)
    if dates and not dates[0] <= today <= dates[1]:
        raise ValueError("Календарь Bustime не покрывает сегодня. Обновите данные через --refresh-feed.")
    if street:
        leaflet(cache)
    backdrop = streets.build(work, street) if street and shutil.which("osmium") else None
    catalogue = venues.build(work, street) if backdrop else None
    return binary, feed, source, street, dates, stops, zone, modes, today, first, backdrop, catalogue


def main():
    parser = argparse.ArgumentParser(description="BMWF • поиск места встречи и маршрутов")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--gtfs", type=Path, help="Доверенный GTFS Schedule ZIP")
    group.add_argument("--archive", action="store_true", help="Архивный mdb-3226")
    group.add_argument("--moscow", action="store_true", help="Москва, оценочный GTFS и карта")
    group.add_argument("--oblast", action="store_true", help="Москва и область, требуется osmium-tool")
    maps = parser.add_mutually_exclusive_group()
    maps.add_argument("--central-pbf", type=Path, help="Локальный файл ЦФО для обрезки с --oblast")
    maps.add_argument("--osm", type=Path, help="Свой регион OSM PBF")
    parser.add_argument("--refresh", action="store_true", help="Обновить выгрузку и карту")
    parser.add_argument("--refresh-feed", action="store_true", help="Обновить только расписание (если изменилось)")
    parser.add_argument("--refresh-map", action="store_true", help="Обновить только карту OSM (если изменилась)")
    parser.add_argument("--prepare-only", action="store_true", help="Подготовить индексы и базу MOTIS без запуска HTTP-сервера")
    parser.add_argument("--motis", type=Path, help=f"Свой бинарный файл MOTIS {VERSION}")
    parser.add_argument("--bind", default=os.getenv("BMWF_BIND", LOCAL), help="Адрес прослушивания (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.getenv("BMWF_PORT", "8765")))
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("BMWF_DATA_DIR", str(ROOT / ".bmwf"))))
    parser.add_argument("--cache-dir", type=Path, default=Path(os.getenv("BMWF_CACHE_DIR")) if os.getenv("BMWF_CACHE_DIR") else None)
    parser.add_argument("--trusted-hosts", default=os.getenv("BMWF_TRUSTED_HOSTS", ""), help="Доверенные Host через запятую")
    parser.add_argument("--trusted-proxies", default=os.getenv("BMWF_TRUSTED_PROXIES", ""), help="Доверенные IP reverse proxy через запятую")
    parser.add_argument("--max-searches", type=int, default=int(os.getenv("BMWF_MAX_SEARCHES", "1")))
    parser.add_argument("--max-lookups", type=int, default=int(os.getenv("BMWF_MAX_LOOKUPS", "4")))
    args = parser.parse_args()
    if args.central_pbf and not args.oblast:
        parser.error("--central-pbf используется вместе с --oblast")
    if args.central_pbf and not args.central_pbf.is_file():
        parser.error("Не найден локальный файл ЦФО")
    if args.max_searches < 1 or args.max_lookups < 1:
        parser.error("--max-searches и --max-lookups должны быть >= 1")

    work = args.data_dir.resolve()
    cache = args.cache_dir.resolve() if args.cache_dir else work
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)

    if args.prepare_only:
        binary, feed, _, street, _, _, _, _, _, first, _, _ = prepare_dataset(args, work, cache)
        with router(binary, feed, work, first, street):
            print(f"BMWF {APP_VERSION} • данные подготовлены в {work}", flush=True)
        return

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    with Server((args.bind, args.port), Handler) as server:
        server.trusted_hosts = parse_csv_set(args.trusted_hosts)
        server.trusted_proxies = parse_csv_set(args.trusted_proxies)
        server.work_dir = work
        server.cache_dir = cache
        binary, feed, source, street, dates, stops, zone, modes, today, first, backdrop, catalogue = prepare_dataset(args, work, cache)
        server.backdrop = backdrop
        server.tile_cache = streets.TileCache(cache) if street else None
        with router(binary, feed, work, first, street) as address:
            server.motis_address = address
            mp = work / "import-manifest.json"
            server.manifest = json.loads(mp.read_text(encoding="utf-8")) if mp.is_file() else {}
            planner = Planner(address, stops, zone, first, DAYS, streets=bool(street))
            planner.catalogue = catalogue
            if dates:
                planner.first, planner.last = max(first, dates[0]), min(planner.last, dates[1])
            server.lookup = threading.BoundedSemaphore(args.max_lookups)
            server.planner = planner
            server.busy = threading.BoundedSemaphore(args.max_searches)
            server.network = dict(
                version=APP_VERSION,
                stops=list(stops.values()),
                zone=zone.key,
                source=source,
                categories={k: v[0] for k, v in venues.GROUPS.items()} if catalogue else {},
                streets=bool(street),
                backdrop=bool(server.backdrop),
                tiles=["city", "soft"] if street else [],
                dates=list(map(str, dates or [])),
                cityOnly=args.moscow and not args.osm,
                modes=modes,
                first=str(planner.first),
                last=str(planner.last),
                date=str(min(today + timedelta(days=1), planner.last)),
            )
            host_label = "localhost" if args.bind == LOCAL else args.bind
            print(f"BMWF • http://{host_label}:{server.server_port} • Ctrl+C для выхода", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except MapError as error:
        raise SystemExit(f"Ошибка карты: {error}") from error
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Ошибка запуска: {error}. Проверьте GTFS и import.log.") from error
