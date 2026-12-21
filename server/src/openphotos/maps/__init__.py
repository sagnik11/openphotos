"""Self-hosted map tiles (OP-044): PMTiles archives served from this server only.

* ``pmtiles``  the file format: header, directories, validation.
* ``bundled``  the world basemap that ships in the image (``server/assets/maps``).
* ``registry`` extra archives stored in the bucket under ``maps/`` and the manifest that lists them.
* ``style``    the MapLibre style and glyph files, all pointing back at this server.

The HTTP side is ``openphotos.api.maps``; the CLI is ``openphotos maps``.
"""
