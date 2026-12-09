"""Scotland Yard board graph and movement rules loaded from connections.txt."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

LEGAL_START_POSITIONS: Tuple[int, ...] = (
    13,
    26,
    29,
    34,
    50,
    53,
    91,
    94,
    103,
    112,
    117,
    132,
    138,
    141,
    155,
    174,
    197,
    198,
)

LEGAL_START_SET: frozenset[int] = frozenset(LEGAL_START_POSITIONS)
REVEAL_ROUNDS: frozenset[int] = frozenset((3, 8, 13, 18, 24))
MAX_ROUNDS: int = 24
MAX_BLACK_TICKETS: int = 5
MAX_BLACK_CARDS: int = MAX_BLACK_TICKETS

TRANSPORT_MODES: Tuple[str, ...] = ("taxi", "bus", "underground", "water")
DETECTIVE_MODES: Tuple[str, ...] = ("taxi", "bus", "underground")
PUBLIC_TICKETS: Tuple[str, ...] = ("taxi", "bus", "underground", "secret")

ROUTE_LABELS: Dict[str, str] = {
    "taxi": "Taxi",
    "bus": "Bus",
    "underground": "Underground",
    "water": "Waterway",
}

MODE_LABELS: Dict[str, str] = {
    "taxi": "Taxi",
    "bus": "Bus",
    "underground": "Underground",
    "water": "Black Ticket (Waterway)",
    "secret": "Black Ticket",
}

_MODE_ALIASES: Dict[str, str] = {
    "taxi": "taxi",
    "bus": "bus",
    "underground": "underground",
    "subway": "underground",
    "water": "water",
    "waterway": "water",
    "waterways": "water",
    "ferry": "water",
    "river": "water",
}


def normalize_mode(mode: str) -> str:
    """Normalize transport mode names (e.g. 'waterways' -> 'water')."""
    key = mode.strip().lower()
    if key not in _MODE_ALIASES:
        raise ValueError(
            f"Invalid transport mode '{mode}'. Must be one of: taxi, bus, underground, waterways."
        )
    return _MODE_ALIASES[key]


class BoardGraph:
    """Undirected multi-edge graph representing Scotland Yard station connections."""

    def __init__(self, adjacency: Dict[int, Dict[str, Set[int]]], edge_count: int) -> None:
        self._adjacency = adjacency
        self.edge_count = edge_count
        self.stations: Tuple[int, ...] = tuple(sorted(adjacency.keys()))
        self.station_set: frozenset[int] = frozenset(self.stations)

    @classmethod
    def from_file(cls, path: Path) -> "BoardGraph":
        """Load station connections from a whitespace-delimited connections.txt file."""
        adjacency: Dict[int, Dict[str, Set[int]]] = defaultdict(
            lambda: {mode: set() for mode in TRANSPORT_MODES}
        )
        edge_count = 0
        with path.open("r", encoding="utf-8") as handle:
            for line_num, raw in enumerate(handle, start=1):
                stripped = raw.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = stripped.split()
                if len(parts) != 3:
                    raise ValueError(
                        f"Malformed line {line_num} in {path}: expected '<a> <b> <mode>', got {raw!r}"
                    )
                a, b = int(parts[0]), int(parts[1])
                mode = normalize_mode(parts[2])
                adjacency[a][mode].add(b)
                adjacency[b][mode].add(a)
                edge_count += 1

        # Verify all legal start positions exist in the graph
        missing_starts = [s for s in LEGAL_START_POSITIONS if s not in adjacency]
        if missing_starts:
            raise ValueError(f"Starting positions missing from connections file: {missing_starts}")

        return cls(dict(adjacency), edge_count)

    def has_station(self, station: int) -> bool:
        return station in self.station_set

    def get_neighbors(
        self, station: int, allowed_modes: Iterable[str] = TRANSPORT_MODES
    ) -> Dict[str, List[int]]:
        """Return sorted destination stations reachable from `station`, grouped by mode."""
        if station not in self._adjacency:
            raise ValueError(f"Unknown station: {station}")
        modes = [normalize_mode(m) for m in allowed_modes]
        node_edges = self._adjacency[station]
        return {mode: sorted(node_edges[mode]) for mode in modes}

    def is_legal_move(self, from_station: int, to_station: int, mode: str) -> bool:
        """Check whether moving from `from_station` to `to_station` via `mode` is legal."""
        canonical = normalize_mode(mode)
        if from_station not in self._adjacency or to_station not in self._adjacency:
            return False
        return to_station in self._adjacency[from_station][canonical]

    def available_modes_between(self, from_station: int, to_station: int) -> List[str]:
        """List all transport modes connecting `from_station` to `to_station`."""
        if from_station not in self._adjacency:
            return []
        node_edges = self._adjacency[from_station]
        return [m for m in TRANSPORT_MODES if to_station in node_edges[m]]

    def compute_possible_locations(
        self,
        moves: List[dict],
        blocked_stations: Optional[Set[int]] = None,
    ) -> List[int]:
        """Compute all stations Mr. X could currently occupy from public logbook moves.

        Each entry in `moves` has:
          - round: int (1..24)
          - public_mode: 'taxi' | 'bus' | 'underground' | 'water' | 'secret'
          - revealed_station: Optional[int] (present on reveal rounds)
        """
        if not moves:
            return list(LEGAL_START_POSITIONS)

        candidates: Set[int] = set(LEGAL_START_POSITIONS)
        blocked = blocked_stations or set()

        for move in moves:
            revealed = move.get("revealed_station")
            if revealed is not None:
                candidates = {int(revealed)}
                continue

            public_mode = move.get("public_mode")
            modes = TRANSPORT_MODES if public_mode == "secret" else (normalize_mode(public_mode),)

            next_candidates: Set[int] = set()
            for origin in candidates:
                node_edges = self._adjacency.get(origin, {})
                for mode in modes:
                    next_candidates.update(node_edges.get(mode, ()))
            if blocked:
                next_candidates -= blocked
            candidates = next_candidates

        return sorted(candidates)
