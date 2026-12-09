# Scotland Yard — Mr. X Movement Tracker

A local Python web application to replace the physical Mr. X logbook in **Scotland Yard**. Supports separate **Mr. X** and **Detectives** views with live updates, strict route validation from `connections.txt`, and automatic reveal rounds.

## Features

- **Two Player Roles**:
  - **Mr. X Console**: Choose from the 18 official starting positions (`13, 26, 29, 34, 50, 53, 91, 94, 103, 112, 117, 132, 138, 141, 155, 174, 197, 198`), view legal moves from your current station across **Taxi**, **Bus**, **Underground**, and **Waterways** routes, and use up to **5 Black Tickets** (required to move through waterways and usable to hide Taxi/Bus/Underground moves as **Black Ticket**), undo mistakes, and optionally lock the Mr. X screen behind a PIN.
  - **Detectives View**: Live-updating 24-round public travel logbook showing **Taxi**, **Bus**, **Underground**, and **Black Ticket** moves, automatically revealing Mr. X's exact station on **Rounds 3, 8, 13, 18, and 24**. Includes a toggleable **Possible Mr. X Stations** deduction calculator and optional **Detective Pawns** tracker with automatic capture detection.
- **Station Connection Lookup**: Inspect all Taxi, Bus, Underground, and Waterway (Black Ticket) connections for stations `1–200` (199 stations, omitting `108`).
- **Zero External Dependencies**: Runs on Python 3 standard library with JSON persistence (`data/games.json`) and Server-Sent Events (SSE) for real-time updates across devices on your local network.

## Running Locally

```bash
python3 app.py
```

By default the server binds to `0.0.0.0:8000` and prints both your local URL (`http://127.0.0.1:8000`) and LAN URL so other players on the same Wi-Fi can open the Detectives view on their phones or laptops.

Optional flags:

```bash
python3 app.py --host 127.0.0.1 --port 8080
```

## Running with Docker Compose (No Code Download Required)

Anyone can run the app using only [docker-compose.yml](docker-compose.yml) — Docker will fetch and build directly from GitHub:

```bash
curl -O https://raw.githubusercontent.com/prashantshukla-qa/scotland-yard-logbook/main/docker-compose.yml
docker compose up -d
```

To use a custom port (e.g. `8080`):

```bash
PORT=8080 docker compose up -d
```

To stop or update later:

```bash
docker compose down
docker compose up -d --build
```

## Running with Docker (Local Build)

Build the image:

```bash
docker build -t scotland-yard-tracker .
```

Run the container (with persistent game state stored in a Docker volume):

```bash
docker run -d --name scotland-yard-tracker -p 8000:8000 -v scotland-yard-data:/app/data scotland-yard-tracker
```

Then open `http://localhost:8000` (or `http://<your-lan-ip>:8000` from other devices on your network).

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Credits

- Board station connection data (`connections.txt`) initially sourced from [AlexElvers/scotland-yard-data](https://github.com/AlexElvers/scotland-yard-data) and updated to match `Scotland_Yard_schematic.svg` (`1–200` omitting `108`).
