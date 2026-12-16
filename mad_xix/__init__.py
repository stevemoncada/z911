"""MAD XIX Jeopardy — game engine package.

Layout:

- ``content``     — the authored game (rounds, categories, clues, Final, team names).
- ``clock``       — the injectable ``Scheduler`` (asyncio in production, manual in tests).
- ``engine``      — the authoritative rules state machine (``GameEngine``).
- ``projections`` — host / public / player views of the live state.
- ``store``       — SQLite persistence for content and live-state snapshots.

The web layer (HTTP + WebSocket) and the MCP clue editor are separate modules that drive these.
"""
