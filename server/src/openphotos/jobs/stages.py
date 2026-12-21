"""Pipeline stage names, shared so the enqueuing side (upload completion) and the handlers agree.

The ``metadata`` stage reads the original once to resolve the capture date, GPS, camera and
video facts; later stages (``place``, ``thumb`` ...) depend on its output.
"""

STAGE_METADATA = "metadata"
