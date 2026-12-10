"""Course VPS backend package (stdlib-only service).

Deployed to the course platform at /groups/qinhongyan/.
The platform runs `python server.py` with PORT=8000 and a writable /data.
"""

from __future__ import annotations

__all__ = ["server"]