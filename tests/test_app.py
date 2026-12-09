"""Unit and HTTP integration tests for Scotland Yard Movement Tracker."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_server
from game_store import GameError, GameStore
from graph import LEGAL_START_POSITIONS, REVEAL_ROUNDS, BoardGraph

CONNECTIONS_FILE = ROOT / "connections.txt"


class GraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.graph = BoardGraph.from_file(CONNECTIONS_FILE)

    def test_loaded_all_stations_and_edges(self) -> None:
        self.assertEqual(len(self.graph.stations), 199)
        self.assertEqual(self.graph.edge_count, 466)
        self.assertFalse(self.graph.has_station(108))
        self.assertTrue(self.graph.has_station(200))
        for start in LEGAL_START_POSITIONS:
            self.assertTrue(self.graph.has_station(start))

    def test_bidirectional_and_waterways_connections(self) -> None:
        self.assertTrue(self.graph.is_legal_move(118, 115, "water"))
        self.assertTrue(self.graph.is_legal_move(115, 118, "waterways"))
        self.assertTrue(self.graph.is_legal_move(115, 157, "water"))
        self.assertTrue(self.graph.is_legal_move(157, 194, "water"))
        self.assertFalse(self.graph.is_legal_move(118, 157, "water"))

    def test_underground_bus_taxi_connections(self) -> None:
        self.assertTrue(self.graph.is_legal_move(13, 46, "underground"))
        self.assertTrue(self.graph.is_legal_move(13, 52, "bus"))
        self.assertTrue(self.graph.is_legal_move(13, 24, "taxi"))
        self.assertFalse(self.graph.is_legal_move(13, 46, "taxi"))


class GameStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = BoardGraph.from_file(CONNECTIONS_FILE)
        self.tmp = tempfile.TemporaryDirectory()
        self.store = GameStore(
            graph=self.graph,
            storage_path=Path(self.tmp.name) / "games.json",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _pick_first_open_move(self, game_id: str, pin: str = "") -> tuple[int, str]:
        state = self.store.get_state(game_id, role="mrx", pin=pin)
        for mode in ("taxi", "bus", "underground", "water"):
            for opt in state["legal_moves"][mode]:
                if not opt["blocked_by"] and not opt.get("blocked_by_no_black_ticket"):
                    return opt["station"], mode
        raise AssertionError("No legal moves available")

    def test_legal_and_illegal_start_positions(self) -> None:
        game = self.store.create_game(title="Start Check")
        gid = game["game_id"]

        with self.assertRaises(GameError):
            self.store.set_mrx_start(gid, station=1)
        with self.assertRaises(GameError):
            self.store.set_mrx_start(gid, station=118)
        with self.assertRaises(GameError):
            self.store.set_mrx_start(gid, station=200)

        state = self.store.set_mrx_start(gid, station=13)
        self.assertEqual(state["start_station"], 13)
        self.assertEqual(state["current_station"], 13)
        self.assertEqual(state["status"], "active")

    def test_reveal_rounds_3_8_13_18_24_and_no_leaks(self) -> None:
        game = self.store.create_game(title="Full 24 Rounds", mrx_pin="4321")
        gid = game["game_id"]

        # PIN blocks detective/unauthorized Mr. X access
        with self.assertRaises(GameError) as ctx:
            self.store.get_state(gid, role="mrx", pin="wrong")
        self.assertEqual(ctx.exception.status_code, 403)

        self.store.set_mrx_start(gid, station=13, pin="4321")

        for r in range(1, 25):
            dest, mode = self._pick_first_open_move(gid, pin="4321")
            use_black = r == 2
            mrx_state = self.store.record_mrx_move(
                gid, to_station=dest, mode=mode, black_ticket=use_black, pin="4321"
            )
            det_state = self.store.get_state(gid, role="detectives")

            # Detective payload must never expose Mr. X's secret fields mid-game
            if r < 24:
                self.assertNotIn("current_station", det_state)
                self.assertNotIn("start_station", det_state)
                self.assertIsNone(det_state["final_reveal"])

            last_det_move = det_state["moves"][-1]
            self.assertEqual(last_det_move["round"], r)
            if r in REVEAL_ROUNDS:
                self.assertTrue(last_det_move["is_reveal"])
                self.assertEqual(last_det_move["revealed_station"], dest)
                self.assertEqual(det_state["last_revealed"], {"round": r, "station": dest})
                if r < 24:
                    self.assertEqual(det_state["possible_locations"], [dest])
            else:
                self.assertFalse(last_det_move["is_reveal"])
                self.assertIsNone(last_det_move["revealed_station"])
                self.assertIn(dest, det_state["possible_locations"])

            if r == 2:
                self.assertEqual(last_det_move["public_mode"], "secret")

            if r == 24:
                self.assertEqual(mrx_state["status"], "escaped")
                self.assertEqual(det_state["status"], "escaped")
                self.assertIsNotNone(det_state["final_reveal"])

    def test_detective_capture_and_waterways_restriction(self) -> None:
        game = self.store.create_game(title="Capture Test")
        gid = game["game_id"]
        self.store.set_mrx_start(gid, station=13)
        self.store.record_mrx_move(gid, to_station=46, mode="underground")

        # Add detective at station 13 and move via underground to 46
        self.store.add_detective(gid, name="Red", station=13)
        # Detectives cannot use waterways
        det_id = self.store.get_state(gid, role="detectives")["detectives"][0]["id"]
        with self.assertRaises(GameError):
            self.store.move_detective(gid, det_id, to_station=46, mode="water")

        det_state = self.store.move_detective(gid, det_id, to_station=46, mode="underground")
        self.assertEqual(det_state["status"], "captured")
        self.assertEqual(det_state["captured_by"], {"detective": "Red", "station": 46})

    def test_five_black_tickets_replace_waterways_and_hide_vehicles(self) -> None:
        game = self.store.create_game(title="Black Tickets Test")
        gid = game["game_id"]
        self.assertEqual(game["black_tickets_total"], 5)
        self.assertEqual(game["black_tickets_remaining"], 5)

        # Waterways move WITHOUT a black ticket must be rejected (no waterways ticket exists)
        self.store.set_mrx_start(gid, station=91)
        self.store.record_mrx_move(gid, to_station=105, mode="taxi", black_ticket=True)   # Black 1 (hide taxi)
        self.store.record_mrx_move(gid, to_station=118, mode="bus", black_ticket=True)    # Black 2 (hide bus)

        with self.assertRaises(GameError):
            self.store.record_mrx_move(gid, to_station=115, mode="water", black_ticket=False)

        # Waterways move WITH a black ticket succeeds (Round 3 reveal at 115)
        self.store.record_mrx_move(gid, to_station=115, mode="water", black_ticket=True)  # Black 3 (water, R3 reveal)

        det = self.store.get_state(gid, role="detectives")
        self.assertEqual(det["black_tickets_used"], 3)
        self.assertEqual(det["black_tickets_remaining"], 2)
        self.assertEqual(det["moves"][0]["public_mode_label"], "Black Ticket")
        self.assertEqual(det["moves"][2]["public_mode_label"], "Black Ticket")
        self.assertEqual(det["moves"][2]["revealed_station"], 115)

        # Black 4 (water 115 -> 157): possible_locations for detectives includes water & taxi neighbors of 115
        self.store.record_mrx_move(gid, to_station=157, mode="water", black_ticket=True)
        det = self.store.get_state(gid, role="detectives")
        self.assertIn(157, det["possible_locations"])
        self.assertIn(118, det["possible_locations"])
        self.assertIn(102, det["possible_locations"])

        # Black 5 (bus 157 -> 185)
        self.store.record_mrx_move(gid, to_station=185, mode="bus", black_ticket=True)
        mrx = self.store.get_state(gid, role="mrx")
        self.assertEqual(mrx["black_tickets_remaining"], 0)

        # 6th black ticket must fail
        with self.assertRaises(GameError):
            self.store.record_mrx_move(gid, to_station=153, mode="underground", black_ticket=True)

        # Normal bus move still works with 0 black tickets left (185 -> 157 via bus, then check water blocked)
        self.store.record_mrx_move(gid, to_station=157, mode="bus", black_ticket=False)
        mrx = self.store.get_state(gid, role="mrx")
        self.assertEqual(mrx["current_station"], 157)
        self.assertTrue(all(opt["blocked_by_no_black_ticket"] for opt in mrx["legal_moves"]["water"]))

        # Waterways move fails when 0 black tickets remain
        with self.assertRaises(GameError):
            self.store.record_mrx_move(gid, to_station=194, mode="water", black_ticket=True)

        # Undoing back to before the 5th black ticket restores 1 black ticket
        self.store.undo_mrx_move(gid)  # undo bus 157
        mrx = self.store.undo_mrx_move(gid)  # undo 5th black ticket
        self.assertEqual(mrx["black_tickets_remaining"], 1)


class HttpApiIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            connections_path=CONNECTIONS_FILE,
            storage_path=Path(self.tmp.name) / "http_games.json",
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None, pin: str = "") -> tuple[int, dict]:
        headers = {}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if pin:
            headers["X-MrX-Pin"] = pin
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            try:
                return err.code, json.loads(err.read().decode("utf-8"))
            finally:
                err.close()

    def test_http_end_to_end_flow(self) -> None:
        status, meta = self._req("/api/meta")
        self.assertEqual(status, 200)
        self.assertEqual(meta["reveal_rounds"], [3, 8, 13, 18, 24])
        self.assertEqual(len(meta["legal_start_positions"]), 18)

        status, st118 = self._req("/api/stations/118")
        self.assertEqual(status, 200)
        self.assertEqual(st118["connections"]["water"], [115])

        status, st200 = self._req("/api/stations/200")
        self.assertEqual(status, 200)
        self.assertEqual(st200["connections"]["taxi"], [173, 175, 199])

        status, _ = self._req("/api/stations/108")
        self.assertEqual(status, 404)

        status, created = self._req("/api/games", method="POST", body={"title": "LAN Game", "mrx_pin": "99"})
        self.assertEqual(status, 201)
        gid = created["game_id"]

        # Unauthorized Mr. X read fails
        status, _ = self._req(f"/api/games/{gid}?role=mrx")
        self.assertEqual(status, 403)

        # Mr. X starts at 112 -> R1 taxi 125 -> R2 taxi 113 -> R3 taxi 114 (Reveal!)
        status, _ = self._req(f"/api/games/{gid}/mrx/start", method="POST", body={"station": 112}, pin="99")
        self.assertEqual(status, 200)

        status, _ = self._req(
            f"/api/games/{gid}/mrx/move",
            method="POST",
            body={"to_station": 125, "mode": "taxi"},
            pin="99",
        )
        self.assertEqual(status, 200)

        status, _ = self._req(
            f"/api/games/{gid}/mrx/move",
            method="POST",
            body={"to_station": 113, "mode": "taxi"},
            pin="99",
        )
        self.assertEqual(status, 200)

        # Before Round 3, detectives see no revealed station
        status, det = self._req(f"/api/games/{gid}?role=detectives")
        self.assertEqual(status, 200)
        self.assertIsNone(det["last_revealed"])

        # Round 3 move reveals station 114 to Detectives
        status, _ = self._req(
            f"/api/games/{gid}/mrx/move",
            method="POST",
            body={"to_station": 114, "mode": "taxi"},
            pin="99",
        )
        self.assertEqual(status, 200)

        status, det = self._req(f"/api/games/{gid}?role=detectives")
        self.assertEqual(status, 200)
        self.assertEqual(det["last_revealed"], {"round": 3, "station": 114})
        self.assertEqual(det["possible_locations"], [114])

        # Verify homepage HTML and static assets are served
        for asset, expected_snippet in (
            ("/", "Scotland Yard Tracker"),
            ("/styles.css", ".logbook-grid"),
            ("/app.js", "MODE_ORDER"),
        ):
            with urlopen(f"http://127.0.0.1:{self.port}{asset}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn(expected_snippet, body)


if __name__ == "__main__":
    unittest.main()
