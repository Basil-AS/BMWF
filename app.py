"""Launch a local stop-to-stop planner backed by MOTIS."""
import argparse
import contextlib
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import ipaddress
import socket
import subprocess
import threading
import time
import urllib.request

from network_data import VERSION, SNAPSHOT, MOSCOW_SHA, catalog, demo, digest, download, install
from planner import Planner, RoutingError

ROOT = Path(__file__).resolve().parent
LOCAL = str(ipaddress.IPv4Address(socket.INADDR_LOOPBACK))
DAYS = 15
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


@contextlib.contextmanager
def router(binary, feed, work, first):
    with socket.socket() as sock:
        sock.bind((LOCAL, 0))
        port = sock.getsockname()[1]
    address = f"http://{LOCAL}:{port}"
    # A stable relative name keeps user-controlled paths out of YAML.
    local = work / "network.zip"
    if not local.exists() or digest(local) != digest(feed):
        shutil.copyfile(feed, local)
    config = (f"server:\n  host: {LOCAL}\n  port: {port}\n"
              f"timetable:\n  first_day: {first}\n  num_days: {DAYS}\n"
              "  datasets:\n    net:\n      path: network.zip\n")
    (work / "config.yml").write_text(config, encoding="utf-8")
    print("Подготовка расписания…", flush=True)
    with (work / "import.log").open("w") as log:
        subprocess.run([binary, "import"], cwd=work, stdout=log, stderr=log, check=True)
    proc = subprocess.Popen([binary, "server"], cwd=work, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(150):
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


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, payload, kind="application/json"):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def valid_host(self):
        return self.headers.get("Host") in (f"localhost:{self.server.server_port}",
                                            f"{LOCAL}:{self.server.server_port}")

    def do_GET(self):
        if not self.valid_host():
            return self.send(403, {})
        if self.path == "/network":
            return self.send(200, self.server.network)
        if self.path in ASSETS:
            name, kind = ASSETS[self.path]
            return self.send(200, (ROOT / "web" / name).read_bytes(), kind)
        self.send(404, {})

    def do_POST(self):
        if (not self.valid_host() or self.path != "/search" or
                self.headers.get_content_type() != "application/json" or
                self.headers.get("Origin", "http://" + self.headers["Host"]) != "http://" + self.headers["Host"]):
            return self.send(403, {})
        if not self.server.busy.acquire(False):
            return self.send(429, {"error": "Уже идёт расчёт. Повторите через несколько секунд."})
        try:
            self.connection.settimeout(10)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 8192:
                return self.send(413, {})
            data = json.loads(self.rfile.read(size))
            self.send(200, self.server.planner.search(data))
        except RoutingError as exc:
            self.send(502, {"error": str(exc)})
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            self.send(400, {"error": "Проверьте остановки, период, ограничения и время возвращения."})
        finally:
            self.server.busy.release()


def main():
    parser = argparse.ArgumentParser(description="BMWF • локальный поиск встречи")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--gtfs", type=Path, help="Доверенный GTFS Schedule ZIP")
    group.add_argument("--moscow", action="store_true", help="Загрузить архивный mdb-3226")
    parser.add_argument("--motis", type=Path, help=f"Свой бинарный файл MOTIS {VERSION}")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    work = ROOT / ".bmwf"
    work.mkdir(exist_ok=True, mode=0o700)
    with ThreadingHTTPServer((LOCAL, args.port), Handler) as server:
        binary = args.motis.resolve() if args.motis else install(work)
        if subprocess.check_output([binary, "--version"], text=True).strip().lstrip("v") != VERSION:
            raise ValueError(f"Используйте MOTIS {VERSION}")
        if args.gtfs:
            feed, source = args.gtfs.resolve(), "local"
        elif args.moscow:
            feed, source = download(SNAPSHOT, work / "mdb-3226.zip", MOSCOW_SHA), "moscow"
        else:
            feed, source = demo(work / "demo.zip"), "demo"
        if digest(feed) == MOSCOW_SHA:
            source = "moscow"
        stops, zone, modes = catalog(feed)
        today = datetime.now(zone).date()
        first = today - timedelta(days=1)
        with router(binary, feed, work, first) as address:
            planner = Planner(address, stops, zone, first, DAYS)
            server.planner = planner
            server.busy = threading.Lock()
            server.network = dict(stops=list(stops.values()), zone=zone.key, source=source,
                                  modes=modes, first=str(first), last=str(planner.last),
                                  date=str(today + timedelta(days=1)))
            print(f"BMWF • http://localhost:{server.server_port} • Ctrl+C для выхода", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Ошибка запуска: {error}. Проверьте GTFS и .bmwf/import.log.") from error
