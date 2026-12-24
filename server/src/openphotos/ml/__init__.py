"""Smart search and faces: what both need (docs/design/search-and-people.md).

* ``manifest``: which model files there are, pinned by size and SHA-256.
* ``files``: fetching them once, keeping them in the bucket, checking them on every load.
* ``sessions``: running them, and dropping them from memory when nobody asks for a while.
* ``vectors``: normalised float16 vectors, sealed for the database.
* ``features``: the two features, their switches and what is still to do.
* ``progress``: timing, cost and the pause above $1.00 (``prices``).
* ``work``: the frame around one ``embed`` or ``faces`` job.
* ``erase``: deleting everything a feature has stored.
* ``faces_*``: finding, comparing and grouping faces: numbers only, no I/O.

numpy, onnxruntime and tokenizers are imported inside functions, here and in what is built on this
package, so a process that does not use them starts as fast as without them. ``faces_*`` need numpy
from their first line: import them inside functions too.
"""
