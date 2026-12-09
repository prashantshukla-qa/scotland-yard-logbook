"""Thread-safe Scotland Yard game state manager with JSON persistence and SSE notifications."""

from __future__ import annotations

import json
import os
import queue
import random
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from graph import (
    DETECTIVE_MODES,
    LEGAL_START_POSITIONS,
    LEGAL_START_SET,
    MAX_BLACK_TICKETS,
    MAX_ROUNDS,
    MODE_LABELS,
    REVEAL_ROUNDS,
    ROUTE_LABELS,
    TRANSPORT_MODES,
    BoardGraph,
    normalize_mode,
)

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DEFAULT_DETECTIVE_COLORS = (
    ("Red", "#ef4444"),
    ("Blue", "#3b82f6"),
    ("Yellow", "#eab308"),
    ("Green", "#22c55e"),
    ("Purple", "#a855f7"),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class GameError(ValueError):
    """Domain validation error returned as HTTP 400/403/404."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class GameStore:
    """Manages active Scotland Yard tracker games and broadcasts updates."""

    def __init__(self, graph: BoardGraph, storage_path: Optional[Path] = None) -> None:
        self.graph = graph
        self.storage_path = storage_path
        self._lock = threading.RLock()
        self._games: Dict[str, Dict[str, Any]] = {}
        self._subscribers: Dict[str, Set[queue.Queue]] = {}
        if self.storage_path is not None:
            self._load()

    def _load(self) -> None:
        if self.storage_path is None or not self.storage_path.exists():
            return
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("games"), dict):
                self._games = data["games"]
        except (OSError, json.JSONDecodeError):
            # Start clean if persistence file is corrupted/unreadable
            self._games = {}

    def _save(self) -> None:
        if self.storage_path is None:
            return
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.storage_path.with_suffix(".tmp")
        payload = json.dumps({"games": self._games}, indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.storage_path)

    def _notify(self, game_id: str) -> None:
        subs = list(self._subscribers.get(game_id, ()))
        for q in subs:
            try:
                q.put_nowait("update")
            except queue.Full:
                pass

    def subscribe(self, game_id: str) -> queue.Queue:
        with self._lock:
            self._require_game(game_id)
            q: queue.Queue = queue.Queue(maxsize=32)
            self._subscribers.setdefault(game_id, set()).add(q)
            return q

    def unsubscribe(self, game_id: str, q: queue.Queue) -> None:
        with self._lock:
            subs = self._subscribers.get(game_id)
            if subs:
                subs.discard(q)

    def _generate_code(self) -> str:
        for _ in range(50):
            code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
            if code not in self._games:
                return code
        return secrets.token_hex(4).upper()

    def _require_game(self, game_id: str) -> Dict[str, Any]:
        code = game_id.strip().upper()
        game = self._games.get(code)
        if game is None:
            raise GameError(f"Game '{code}' not found.", status_code=404)
        return game

    @staticmethod
    def _verify_mrx_pin(game: Dict[str, Any], pin: Optional[str]) -> None:
        expected = game.get("mrx_pin") or ""
        if expected and (pin or "").strip() != expected:
            raise GameError("Invalid Mr. X PIN.", status_code=403)

    def list_games(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = []
            for game in self._games.values():
                items.append(
                    {
                        "game_id": game["game_id"],
                        "title": game["title"],
                        "status": game["status"],
                        "round": len(game["moves"]),
                        "max_rounds": MAX_ROUNDS,
                        "has_pin": bool(game.get("mrx_pin")),
                        "detective_count": len(game.get("detectives", [])),
                        "updated_at": game["updated_at"],
                    }
                )
            items.sort(key=lambda g: g["updated_at"], reverse=True)
            return items

    def create_game(self, title: Optional[str] = None, mrx_pin: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            game_id = self._generate_code()
            now = _utc_now_iso()
            clean_title = (title or "").strip() or f"Case {game_id}"
            clean_pin = (mrx_pin or "").strip()
            game: Dict[str, Any] = {
                "game_id": game_id,
                "title": clean_title[:60],
                "mrx_pin": clean_pin,
                "status": "setup",
                "start_station": None,
                "current_station": None,
                "moves": [],
                "detectives": [],
                "captured_by": None,
                "created_at": now,
                "updated_at": now,
            }
            self._games[game_id] = game
            self._save()
            return self.get_state(game_id, role="detectives")

    def delete_game(self, game_id: str) -> None:
        with self._lock:
            code = game_id.strip().upper()
            if code not in self._games:
                raise GameError(f"Game '{code}' not found.", status_code=404)
            del self._games[code]
            self._save()

    def reset_game(self, game_id: str, pin: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            self._verify_mrx_pin(game, pin)
            game["status"] = "setup"
            game["start_station"] = None
            game["current_station"] = None
            game["moves"] = []
            game["captured_by"] = None
            for det in game["detectives"]:
                det["history"] = [det["station"]]
            game["updated_at"] = _utc_now_iso()
            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="mrx", pin=pin)

    def set_mrx_start(
        self,
        game_id: str,
        station: Optional[int] = None,
        random_choice: bool = False,
        pin: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            self._verify_mrx_pin(game, pin)
            if game["moves"]:
                raise GameError("Cannot change starting position after Round 1 has started.")

            occupied = {d["station"] for d in game["detectives"]}
            if random_choice:
                available = [s for s in LEGAL_START_POSITIONS if s not in occupied]
                if not available:
                    raise GameError("All legal starting positions are currently occupied by detectives.")
                chosen = random.choice(available)
            else:
                if station is None:
                    raise GameError("Provide a starting station or choose random.")
                chosen = int(station)
                if chosen not in LEGAL_START_SET:
                    raise GameError(
                        f"Station {chosen} is not a legal Mr. X starting position. "
                        f"Allowed: {', '.join(map(str, LEGAL_START_POSITIONS))}."
                    )
                if chosen in occupied:
                    raise GameError(f"Station {chosen} is occupied by a detective.")

            game["start_station"] = chosen
            game["current_station"] = chosen
            game["status"] = "active"
            game["updated_at"] = _utc_now_iso()
            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="mrx", pin=pin)

    def record_mrx_move(
        self,
        game_id: str,
        to_station: int,
        mode: str,
        black_ticket: bool = False,
        pin: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            self._verify_mrx_pin(game, pin)

            if game["status"] == "setup" or game["current_station"] is None:
                raise GameError("Mr. X must select a starting position before moving.")
            if game["status"] != "active":
                raise GameError(f"Game is already finished ({game['status']}).")

            next_round = len(game["moves"]) + 1
            if next_round > MAX_ROUNDS:
                raise GameError(f"Maximum of {MAX_ROUNDS} rounds reached.")

            canonical_mode = normalize_mode(mode)
            from_station = int(game["current_station"])
            dest = int(to_station)

            if not self.graph.is_legal_move(from_station, dest, canonical_mode):
                raise GameError(
                    f"Illegal move: no {ROUTE_LABELS[canonical_mode]} connection from {from_station} to {dest}."
                )

            occupants = [d["name"] for d in game["detectives"] if d["station"] == dest]
            if occupants:
                raise GameError(
                    f"Cannot move to station {dest}: occupied by detective {', '.join(occupants)}."
                )

            if canonical_mode == "water" and not black_ticket:
                raise GameError(
                    "There is no Waterways ticket. Moving through waterways requires a Black Ticket."
                )

            is_reveal = next_round in REVEAL_ROUNDS
            if black_ticket:
                used_black = sum(1 for m in game["moves"] if m.get("black_ticket"))
                if used_black >= MAX_BLACK_TICKETS:
                    raise GameError(
                        f"No Black Tickets remaining ({MAX_BLACK_TICKETS}/{MAX_BLACK_TICKETS} already used)."
                    )
            public_mode = "secret" if black_ticket else canonical_mode

            game["moves"].append(
                {
                    "round": next_round,
                    "from_station": from_station,
                    "to_station": dest,
                    "mode": canonical_mode,
                    "black_ticket": bool(black_ticket),
                    "public_mode": public_mode,
                    "is_reveal": is_reveal,
                    "timestamp": _utc_now_iso(),
                }
            )
            game["current_station"] = dest
            if next_round >= MAX_ROUNDS:
                game["status"] = "escaped"
            game["updated_at"] = _utc_now_iso()

            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="mrx", pin=pin)

    def undo_mrx_move(self, game_id: str, pin: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            self._verify_mrx_pin(game, pin)
            if not game["moves"]:
                raise GameError("No moves to undo.")
            last = game["moves"].pop()
            game["current_station"] = last["from_station"]
            if game["status"] in ("escaped", "captured", "cornered"):
                game["status"] = "active"
                game["captured_by"] = None
            game["updated_at"] = _utc_now_iso()
            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="mrx", pin=pin)

    def add_detective(
        self, game_id: str, name: str, station: int, color: Optional[str] = None
    ) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            station_num = int(station)
            if not self.graph.has_station(station_num):
                raise GameError(f"Unknown station {station_num}.")
            if any(d["station"] == station_num for d in game["detectives"]):
                raise GameError(f"Station {station_num} already has a detective.")

            idx = len(game["detectives"])
            default_name, default_color = DEFAULT_DETECTIVE_COLORS[
                idx % len(DEFAULT_DETECTIVE_COLORS)
            ]
            clean_name = (name or "").strip() or f"Detective {default_name}"
            clean_color = (color or "").strip() or default_color
            det_id = f"det_{secrets.token_hex(3)}"

            game["detectives"].append(
                {
                    "id": det_id,
                    "name": clean_name[:30],
                    "color": clean_color,
                    "station": station_num,
                    "history": [station_num],
                }
            )
            self._check_capture(game, clean_name, station_num)
            game["updated_at"] = _utc_now_iso()
            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="detectives")

    def move_detective(
        self,
        game_id: str,
        detective_id: str,
        to_station: int,
        mode: Optional[str] = None,
        teleport: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            det = next((d for d in game["detectives"] if d["id"] == detective_id), None)
            if det is None:
                raise GameError("Detective not found.", status_code=404)

            dest = int(to_station)
            if not self.graph.has_station(dest):
                raise GameError(f"Unknown station {dest}.")
            if any(d["id"] != detective_id and d["station"] == dest for d in game["detectives"]):
                raise GameError(f"Station {dest} is already occupied by another detective.")

            if not teleport:
                if not mode:
                    raise GameError("Specify transport mode (taxi, bus, or underground).")
                canonical = normalize_mode(mode)
                if canonical not in DETECTIVE_MODES:
                    raise GameError("Detectives can only travel by taxi, bus, or underground.")
                if not self.graph.is_legal_move(det["station"], dest, canonical):
                    raise GameError(
                        f"No {MODE_LABELS[canonical]} connection from {det['station']} to {dest}."
                    )

            det["station"] = dest
            det["history"].append(dest)
            self._check_capture(game, det["name"], dest)
            game["updated_at"] = _utc_now_iso()
            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="detectives")

    def remove_detective(self, game_id: str, detective_id: str) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            before = len(game["detectives"])
            game["detectives"] = [d for d in game["detectives"] if d["id"] != detective_id]
            if len(game["detectives"]) == before:
                raise GameError("Detective not found.", status_code=404)
            game["updated_at"] = _utc_now_iso()
            self._save()
            self._notify(game["game_id"])
            return self.get_state(game["game_id"], role="detectives")

    @staticmethod
    def _check_capture(game: Dict[str, Any], detective_name: str, station: int) -> None:
        if game["status"] == "active" and game["current_station"] == station:
            game["status"] = "captured"
            game["captured_by"] = {"detective": detective_name, "station": station}

    def get_state(
        self, game_id: str, role: str = "detectives", pin: Optional[str] = None
    ) -> Dict[str, Any]:
        with self._lock:
            game = self._require_game(game_id)
            clean_role = role.strip().lower()
            if clean_role not in ("mrx", "detectives"):
                raise GameError("Role must be 'mrx' or 'detectives'.")

            if clean_role == "mrx":
                self._verify_mrx_pin(game, pin)
                return self._serialize_mrx(game)
            return self._serialize_detectives(game)

    def _public_moves(self, game: Dict[str, Any]) -> List[Dict[str, Any]]:
        result = []
        for m in game["moves"]:
            revealed_station = m["to_station"] if m["is_reveal"] else None
            result.append(
                {
                    "round": m["round"],
                    "public_mode": m["public_mode"],
                    "public_mode_label": MODE_LABELS[m["public_mode"]],
                    "is_reveal": m["is_reveal"],
                    "revealed_station": revealed_station,
                    "timestamp": m["timestamp"],
                }
            )
        return result

    def _serialize_common(self, game: Dict[str, Any]) -> Dict[str, Any]:
        public_moves = self._public_moves(game)
        last_revealed = None
        for m in reversed(public_moves):
            if m["revealed_station"] is not None:
                last_revealed = {"round": m["round"], "station": m["revealed_station"]}
                break

        current_round = len(game["moves"])
        next_round = current_round + 1 if current_round < MAX_ROUNDS else None
        next_reveal_round = next((r for r in sorted(REVEAL_ROUNDS) if r > current_round), None)
        black_cards_used = sum(1 for m in game["moves"] if m.get("black_ticket"))
        black_cards_remaining = max(0, MAX_BLACK_TICKETS - black_cards_used)

        detectives_view = []
        for det in game["detectives"]:
            neighbors = self.graph.get_neighbors(det["station"], allowed_modes=DETECTIVE_MODES)
            detectives_view.append(
                {
                    "id": det["id"],
                    "name": det["name"],
                    "color": det["color"],
                    "station": det["station"],
                    "history": list(det["history"]),
                    "legal_moves": neighbors,
                }
            )

        return {
            "game_id": game["game_id"],
            "title": game["title"],
            "status": game["status"],
            "has_pin": bool(game.get("mrx_pin")),
            "current_round": current_round,
            "max_rounds": MAX_ROUNDS,
            "next_round": next_round,
            "next_is_reveal": next_round in REVEAL_ROUNDS if next_round else False,
            "next_reveal_round": next_reveal_round,
            "reveal_rounds": sorted(REVEAL_ROUNDS),
            "black_tickets_total": MAX_BLACK_TICKETS,
            "black_tickets_used": black_cards_used,
            "black_tickets_remaining": black_cards_remaining,
            "black_cards_total": MAX_BLACK_TICKETS,
            "black_cards_used": black_cards_used,
            "black_cards_remaining": black_cards_remaining,
            "legal_start_positions": list(LEGAL_START_POSITIONS),
            "last_revealed": last_revealed,
            "captured_by": game["captured_by"],
            "detectives": detectives_view,
            "created_at": game["created_at"],
            "updated_at": game["updated_at"],
        }

    def _serialize_detectives(self, game: Dict[str, Any]) -> Dict[str, Any]:
        payload = self._serialize_common(game)
        public_moves = self._public_moves(game)
        possible_locations = (
            self.graph.compute_possible_locations(public_moves)
            if game["status"] != "setup"
            else list(LEGAL_START_POSITIONS)
        )
        payload.update(
            {
                "role": "detectives",
                "moves": public_moves,
                "possible_locations": possible_locations,
                "final_reveal": (
                    {
                        "start_station": game["start_station"],
                        "current_station": game["current_station"],
                        "moves": list(game["moves"]),
                    }
                    if game["status"] in ("captured", "escaped")
                    else None
                ),
            }
        )
        return payload

    def _serialize_mrx(self, game: Dict[str, Any]) -> Dict[str, Any]:
        payload = self._serialize_common(game)
        current_station = game["current_station"]
        detective_at_station = {d["station"]: d["name"] for d in game["detectives"]}

        legal_moves: Dict[str, List[Dict[str, Any]]] = {mode: [] for mode in TRANSPORT_MODES}
        total_open_moves = 0
        used_black = sum(1 for m in game["moves"] if m.get("black_ticket"))
        black_remaining = max(0, MAX_BLACK_TICKETS - used_black)
        if current_station is not None and game["status"] == "active":
            raw_neighbors = self.graph.get_neighbors(current_station, allowed_modes=TRANSPORT_MODES)
            for mode, stations in raw_neighbors.items():
                requires_black = mode == "water"
                for dest in stations:
                    blocked_by = detective_at_station.get(dest)
                    no_black_left = requires_black and black_remaining <= 0
                    if not blocked_by and not no_black_left:
                        total_open_moves += 1
                    legal_moves[mode].append(
                        {
                            "station": dest,
                            "blocked_by": blocked_by,
                            "requires_black_ticket": requires_black,
                            "blocked_by_no_black_ticket": no_black_left,
                        }
                    )

        payload.update(
            {
                "role": "mrx",
                "start_station": game["start_station"],
                "current_station": current_station,
                "moves": [
                    {
                        **m,
                        "mode_label": ROUTE_LABELS[m["mode"]],
                        "public_mode_label": MODE_LABELS[m["public_mode"]],
                    }
                    for m in game["moves"]
                ],
                "legal_moves": legal_moves,
                "has_legal_moves": total_open_moves > 0,
            }
        )
        return payload
