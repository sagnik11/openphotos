"""Pure-Python media metadata: EXIF/TIFF, JPEG, PNG, WebP, HEIC and QuickTime/MP4 parsers and
the capture-date resolution rules. Nothing here touches the database or the network; the
``metadata`` job handler (``openphotos.jobs.metadata``) wires it to the encrypted store.
"""
