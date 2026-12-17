"""MAD XIX Jeopardy — game engine package.

Layout:

- ``content``     — the authored game (rounds, categories, clues, Final, team names).
- ``clock``       — the injectable ``Scheduler`` (asyncio in production, manual in tests).
- ``engine``      — the authoritative rules state machine (``GameEngine``).
- ``projections`` — host / public / player views of the live state.
- ``store``       — SQLite persistence for content and live-state snapshots.

- ``server``      — the Starlette app (pages, static, ``/ws``); ``python -m mad_xix`` runs it.
- ``hub``         — WebSocket connections: roles, host authorization, per-role state broadcast.
- ``auth``        — Clerk: host sign-in (session cookie), MCP bearer tokens, the allowlist.
- ``editor``      — the MCP clue-editor tools, mounted at ``/mcp`` by ``server.create_app``.
"""
