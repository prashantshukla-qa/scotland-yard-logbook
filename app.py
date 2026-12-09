"""Local web server for the Scotland Yard Mr. X & Detective Movement Tracker."""

from __future__ import annotations

import argparse
import json
import mimetypes
import queue
import socket
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from game_store import GameError, GameStore
from graph import (
    LEGAL_START_POSITIONS,
    LEGAL_START_SET,
    MAX_BLACK_TICKETS,
    MAX_ROUNDS,
    MODE_LABELS,
    PUBLIC_TICKETS,
    REVEAL_ROUNDS,
    ROUTE_LABELS,
    TRANSPORT_MODES,
    BoardGraph,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_CONNECTIONS_PATH = BASE_DIR / "connections.txt"
DEFAULT_STORAGE_PATH = BASE_DIR / "data" / "games.json"


class ScotlandYardServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying the board graph and game store."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        graph: BoardGraph,
        store: GameStore,
        static_dir: Path = STATIC_DIR,
    ) -> None:
        self.graph = graph
        self.store = store
        self.static_dir = static_dir
        super().__init__(server_address, TrackerRequestHandler)


class TrackerRequestHandler(BaseHTTPRequestHandler):
    """Handles static UI assets, JSON REST API endpoints, and SSE streams."""

    protocol_version = "HTTP/1.1"
    server: ScotlandYardServer

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy broken-pipe/SSE logs unless needed
        pass

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json_body(self) -> Dict[str, Any]:
        length_header = self.headers.get("Content-Length", "0")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise GameError("Invalid Content-Length header.") from exc
        if length == 0:
            return {}
        if length > 1_000_000:
            raise GameError("Request body too large.", status_code=413)
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GameError("Invalid JSON request body.") from exc
        if not isinstance(data, dict):
            raise GameError("JSON body must be an object.")
        return data

    def _extract_pin(self, query: Dict[str, list[str]], body: Optional[Dict[str, Any]] = None) -> Optional[str]:
        header_pin = self.headers.get("X-MrX-Pin")
        if header_pin is not None:
            return header_pin
        if body and "pin" in body and body["pin"] is not None:
            return str(body["pin"])
        query_pins = query.get("pin")
        if query_pins:
            return query_pins[0]
        return None

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (self.server.static_dir / clean).resolve()
        static_root = self.server.static_dir.resolve()
        if not str(target).startswith(str(static_root)) or not target.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "Resource not found.")
            return
        content_type, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{content_type or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _handle_sse(self, game_id: str) -> None:
        try:
            sub_queue = self.server.store.subscribe(game_id)
        except GameError as err:
            self._send_error_json(err.status_code, str(err))
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        try:
            self.wfile.write(b"event: connected\ndata: {\"ok\": true}\n\n")
            self.wfile.flush()
            while True:
                try:
                    _ = sub_queue.get(timeout=20)
                    msg = f"event: update\ndata: {json.dumps({'ts': time.time()})}\n\n".encode("utf-8")
                    self.wfile.write(msg)
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.store.unsubscribe(game_id, sub_queue)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        parts = [p for p in path.split("/") if p]

        try:
            if not path.startswith("/api/"):
                if path in ("/", "/index.html", "/styles.css", "/app.js"):
                    self._serve_static("index.html" if path == "/" else path)
                else:
                    self._serve_static("index.html")
                return

            if path == "/api/meta":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "legal_start_positions": list(LEGAL_START_POSITIONS),
                        "reveal_rounds": sorted(REVEAL_ROUNDS),
                        "max_rounds": MAX_ROUNDS,
                        "max_black_tickets": MAX_BLACK_TICKETS,
                        "max_black_cards": MAX_BLACK_TICKETS,
                        "public_tickets": [
                            {"id": t, "label": MODE_LABELS[t]} for t in PUBLIC_TICKETS
                        ],
                        "transport_modes": [
                            {"id": m, "label": ROUTE_LABELS[m]} for m in TRANSPORT_MODES
                        ],
                        "station_count": len(self.server.graph.stations),
                        "edge_count": self.server.graph.edge_count,
                    },
                )
                return

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "stations":
                try:
                    station_id = int(parts[2])
                except ValueError as exc:
                    raise GameError("Station ID must be an integer.") from exc
                if not self.server.graph.has_station(station_id):
                    raise GameError(f"Station {station_id} not found.", status_code=404)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "station": station_id,
                        "is_legal_mrx_start": station_id in LEGAL_START_SET,
                        "connections": self.server.graph.get_neighbors(station_id),
                    },
                )
                return

            if path == "/api/games":
                self._send_json(HTTPStatus.OK, {"games": self.server.store.list_games()})
                return

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "games":
                game_id = parts[2]
                role = query.get("role", ["detectives"])[0]
                pin = self._extract_pin(query)
                state = self.server.store.get_state(game_id, role=role, pin=pin)
                self._send_json(HTTPStatus.OK, state)
                return

            if len(parts) == 4 and parts[0] == "api" and parts[1] == "games" and parts[3] == "events":
                self._handle_sse(parts[2])
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "API endpoint not found.")
        except GameError as err:
            self._send_error_json(err.status_code, str(err))
        except ValueError as err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(err))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        parts = [p for p in parsed.path.split("/") if p]

        try:
            body = self._read_json_body()

            if parsed.path == "/api/games":
                state = self.server.store.create_game(
                    title=body.get("title"),
                    mrx_pin=body.get("mrx_pin"),
                )
                self._send_json(HTTPStatus.CREATED, state)
                return

            if len(parts) >= 4 and parts[0] == "api" and parts[1] == "games":
                game_id = parts[2]
                pin = self._extract_pin(query, body)

                if parts[3:] == ["reset"]:
                    state = self.server.store.reset_game(game_id, pin=pin)
                    self._send_json(HTTPStatus.OK, state)
                    return

                if parts[3:] == ["mrx", "start"]:
                    state = self.server.store.set_mrx_start(
                        game_id,
                        station=body.get("station"),
                        random_choice=bool(body.get("random", False)),
                        pin=pin,
                    )
                    self._send_json(HTTPStatus.OK, state)
                    return

                if parts[3:] == ["mrx", "move"]:
                    if "to_station" not in body or "mode" not in body:
                        raise GameError("Fields 'to_station' and 'mode' are required.")
                    state = self.server.store.record_mrx_move(
                        game_id,
                        to_station=int(body["to_station"]),
                        mode=str(body["mode"]),
                        black_ticket=bool(
                            body.get("black_card", body.get("black_ticket", False))
                        ),
                        pin=pin,
                    )
                    self._send_json(HTTPStatus.OK, state)
                    return

                if parts[3:] == ["mrx", "undo"]:
                    state = self.server.store.undo_mrx_move(game_id, pin=pin)
                    self._send_json(HTTPStatus.OK, state)
                    return

                if parts[3:] == ["detectives"]:
                    if "station" not in body:
                        raise GameError("Field 'station' is required.")
                    state = self.server.store.add_detective(
                        game_id,
                        name=str(body.get("name", "")),
                        station=int(body["station"]),
                        color=body.get("color"),
                    )
                    self._send_json(HTTPStatus.CREATED, state)
                    return

                if len(parts) == 6 and parts[3] == "detectives" and parts[5] == "move":
                    if "to_station" not in body:
                        raise GameError("Field 'to_station' is required.")
                    state = self.server.store.move_detective(
                        game_id,
                        detective_id=parts[4],
                        to_station=int(body["to_station"]),
                        mode=body.get("mode"),
                        teleport=bool(body.get("teleport", False)),
                    )
                    self._send_json(HTTPStatus.OK, state)
                    return

            self._send_error_json(HTTPStatus.NOT_FOUND, "API endpoint not found.")
        except GameError as err:
            self._send_error_json(err.status_code, str(err))
        except (TypeError, ValueError) as err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(err))

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if len(parts) == 3 and parts[0] == "api" and parts[1] == "games":
                self.server.store.delete_game(parts[2])
                self._send_json(HTTPStatus.OK, {"deleted": True})
                return

            if len(parts) == 5 and parts[0] == "api" and parts[1] == "games" and parts[3] == "detectives":
                state = self.server.store.remove_detective(parts[2], parts[4])
                self._send_json(HTTPStatus.OK, state)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "API endpoint not found.")
        except GameError as err:
            self._send_error_json(err.status_code, str(err))


def _detect_lan_ip() -> Optional[str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        return None
    return None


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    connections_path: Path = DEFAULT_CONNECTIONS_PATH,
    storage_path: Optional[Path] = DEFAULT_STORAGE_PATH,
) -> ScotlandYardServer:
    graph = BoardGraph.from_file(connections_path)
    store = GameStore(graph=graph, storage_path=storage_path)
    return ScotlandYardServer((host, port), graph=graph, store=store)


def main() -> None:
    parser = argparse.ArgumentParser(description="Scotland Yard Movement Tracker Web App")
    parser.add_argument("--host", default="0.0.0.0", help="Host interface to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default: 8000)")
    parser.add_argument(
        "--connections",
        type=Path,
        default=DEFAULT_CONNECTIONS_PATH,
        help="Path to connections.txt",
    )
    parser.add_argument(
        "--data",
        type=Path,
        default=DEFAULT_STORAGE_PATH,
        help="Path to JSON game state persistence file",
    )
    args = parser.parse_args()

    server = create_server(
        host=args.host,
        port=args.port,
        connections_path=args.connections,
        storage_path=args.data,
    )
    actual_port = server.server_address[1]
    print("Scotland Yard Movement Tracker running!")
    print(f"  Local:   http://127.0.0.1:{actual_port}")
    lan_ip = _detect_lan_ip()
    if args.host == "0.0.0.0" and lan_ip:
        print(f"  Network: http://{lan_ip}:{actual_port}")
    print(f"  Loaded {len(server.graph.stations)} stations and {server.graph.edge_count} connections.")
    print("Press Ctrl+C to stop.")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
