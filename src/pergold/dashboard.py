import csv
import json
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import ValidationError

from .config import load_config
from .data_adapter import ExchangeError, LBankREST
from .live_mark import LiveMarkFeed
from .logging_utils import json_text
from .market_data import UTC, DataError
from .neural_signal import DEFAULT_SIGNAL_MODEL
from .workspace import NeuralWindowError, TradingWorkspace, WorkspaceInputError

DEFAULT_DASHBOARD_CONFIG = Path("configs/gold-paper-1000.yaml")

ASSETS = {
    "/": ("index.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/market-chart.js": ("market-chart.js", "text/javascript"),
    "/workspace.js": ("workspace.js", "text/javascript"),
    "/Vazirmatn.woff2": ("Vazirmatn.woff2", "font/woff2"),
    "/Vazirmatn-OFL.txt": ("Vazirmatn-OFL.txt", "text/plain"),
}


class RunCatalog:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    @staticmethod
    def _file(directory: Path, name: str) -> Path:
        path = (directory / name).resolve(strict=True)
        if path.parent != directory or not path.is_file():
            raise FileNotFoundError(name)
        return path

    def _json(self, directory: Path, name: str) -> dict:
        data = json.loads(self._file(directory, name).read_bytes())
        if not isinstance(data, dict):
            raise ValueError(f"{name} must be a JSON object")
        return data

    def _csv(self, directory: Path, name: str) -> list[dict]:
        with self._file(directory, name).open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def _directories(self) -> dict[str, Path]:
        directories = {}
        for metrics in self.root.rglob("metrics.json"):
            directory = metrics.parent.resolve()
            if not directory.is_relative_to(self.root):
                continue
            try:
                self._file(directory, "run.json")
                self._file(directory, "metrics.json")
            except OSError:
                continue
            directories[directory.relative_to(self.root).as_posix()] = directory
        return directories

    def _summary(self, run_id: str, directory: Path) -> dict:
        metadata = self._json(directory, "run.json")
        config = metadata.get("config", {})
        instrument = config.get("instrument", {})
        risk = config.get("risk", {})
        return {
            "id": run_id,
            "mode": metadata.get("mode"),
            "source": metadata.get("source"),
            "strategy": config.get("strategy_id"),
            "strategy_kind": metadata.get("strategy_kind"),
            "symbol": instrument.get("symbol"),
            "interval": instrument.get("interval"),
            "price_basis": instrument.get("price_basis"),
            "leverage": risk.get("leverage"),
            "created": datetime.fromtimestamp(
                self._file(directory, "metrics.json").stat().st_mtime, UTC
            ).isoformat(),
        }

    def list_runs(self) -> list[dict]:
        runs = []
        for run_id, directory in self._directories().items():
            try:
                runs.append(self._summary(run_id, directory))
            except (OSError, ValueError, AttributeError):
                continue
        return sorted(runs, key=lambda run: run["created"], reverse=True)

    def read_run(self, run_id: str) -> dict:
        directory = self._directories().get(run_id)
        if directory is None:
            raise FileNotFoundError(run_id)
        scenario = (
            self._json(directory, "scenario.json") if (directory / "scenario.json").exists() else {}
        )
        return {
            "run": self._summary(run_id, directory),
            "metrics": self._json(directory, "metrics.json"),
            "equity": self._csv(directory, "equity.csv"),
            "trades": self._csv(directory, "trades.csv"),
            "scenario": {key: scenario[key] for key in ("title", "note") if key in scenario},
        }


class DashboardHandler(BaseHTTPRequestHandler):
    def __init__(
        self,
        *args,
        catalog: RunCatalog,
        workspace: TradingWorkspace | None,
        mark_feed: LiveMarkFeed | None,
        **kwargs,
    ) -> None:
        self.catalog = catalog
        self.workspace = workspace
        self.mark_feed = mark_feed
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        port = self.server.server_address[1]
        hosts = (
            {"localhost", "127.0.0.1"} if port == 80 else {f"localhost:{port}", f"127.0.0.1:{port}"}
        )
        if self.headers.get("Host", "").lower() not in hosts:
            self._json_response(403, {"error": "Use the local dashboard address."})
            return
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, content_type = ASSETS[url.path]
            asset = files("pergold").joinpath("ui_assets").joinpath(name)
            self._respond(200, content_type, asset.read_bytes())
            return
        if url.path in {"/api/workspace", "/api/live", "/api/backtest"}:
            self._market_response(url.path, url.query)
            return
        if url.path == "/api/mark-stream":
            self._stream_marks()
            return
        try:
            if url.path == "/api/runs":
                self._json_response(200, {"runs": self.catalog.list_runs()})
            elif url.path == "/api/run":
                ids = parse_qs(url.query).get("id", [])
                if len(ids) != 1:
                    self._json_response(400, {"error": "Select a run."})
                    return
                self._json_response(200, self.catalog.read_run(ids[0]))
            else:
                self._json_response(404, {"error": "Page not found."})
        except FileNotFoundError:
            self._json_response(404, {"error": "Run or result file not found."})
        except (OSError, ValueError, csv.Error, AttributeError):
            self._json_response(422, {"error": "The result files could not be read."})

    def _market_response(self, path: str, query: str) -> None:
        if self.workspace is None:
            self._json_response(503, {"error": "workspace_unavailable"})
            return
        try:
            if path == "/api/workspace":
                data = self.workspace.info()
            else:
                values = parse_qs(query, keep_blank_values=True, max_num_fields=8)
                if any(len(entries) != 1 for entries in values.values()):
                    raise WorkspaceInputError("Each setting may only appear once.")
                options = self.workspace.options(
                    {key: entries[0] for key, entries in values.items()}
                )
                data = (
                    self.workspace.live(options)
                    if path == "/api/live"
                    else self.workspace.backtest(options)
                )
        except ExchangeError as error:
            self.log_error("LBank market request failed: %s", error)
            self._json_response(502, {"error": "exchange_unavailable"})
            return
        except (DataError, KeyError, ArithmeticError, TypeError):
            self._json_response(502, {"error": "incomplete_market_data"})
            return
        except NeuralWindowError:
            self._json_response(422, {"error": "model_window"})
            return
        except (ValidationError, ValueError):
            self._json_response(422, {"error": "invalid_settings"})
            return
        self._json_response(200, data)

    def _stream_marks(self) -> None:
        if self.mark_feed is None:
            self._json_response(503, {"error": "workspace_unavailable"})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            for tick in self.mark_feed.events():
                data = ": heartbeat\n\n" if tick is None else f"data: {json_text(asdict(tick))}\n\n"
                self.wfile.write(data.encode("utf-8"))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json_response(self, status: int, data: dict) -> None:
        self._respond(status, "application/json", json_text(data).encode("utf-8"))

    def _respond(self, status: int, content_type: str, data: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header(
                "Content-Type",
                content_type
                if content_type.startswith("font/")
                else f"{content_type}; charset=utf-8",
            )
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


def create_dashboard_server(
    root: Path,
    port: int,
    workspace: TradingWorkspace | None = None,
    mark_feed: LiveMarkFeed | None = None,
) -> ThreadingHTTPServer:
    if not 0 <= port <= 65535:
        raise ValueError("dashboard port must be between 0 and 65535")
    return ThreadingHTTPServer(
        ("127.0.0.1", port),
        partial(
            DashboardHandler, catalog=RunCatalog(root), workspace=workspace, mark_feed=mark_feed
        ),
    )


def serve_dashboard(
    root: Path, port: int, profile: Path, account_db: Path, model: Path = DEFAULT_SIGNAL_MODEL
) -> None:
    config = load_config(profile)
    with (
        LBankREST(attempts=2, timeout=6) as exchange,
        closing(LiveMarkFeed(config.instrument)) as marks,
    ):
        workspace = TradingWorkspace(config, exchange, account_db, model_path=model)
        with create_dashboard_server(root, port, workspace, marks) as server:
            print(f"perGold UI: http://127.0.0.1:{server.server_address[1]}", flush=True)
            server.serve_forever()
