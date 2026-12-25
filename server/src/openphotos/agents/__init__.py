"""Connecting an app such as Claude to a person's photos (docs/design/connecting-agents.md).

The app speaks MCP to ``/mcp`` with an access token of the auth service (``auth/src/connect.ts``).

* ``tokens``: is this token ours, for ``/mcp``, and still good?
* ``connections``: whose is it, what may it do, and is it still connected?
* ``protocol``: the messages of MCP, in the versions of 2026 and 2025.
* ``registry``: the tools. ``look`` has the ones that read. Nothing else can be reached.
* ``links``: an address for one file, for ten minutes.
"""
