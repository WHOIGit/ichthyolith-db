"""ASGI entrypoint for the ``ichthyolith-db`` REST service.

Run with::

    uvicorn ichthyolith_db.service.asgi:app --host 0.0.0.0 --port 8000 --workers 1
"""

from __future__ import annotations

from ichthyolith_db.service.app import create_ichthyolith_app

app = create_ichthyolith_app()
