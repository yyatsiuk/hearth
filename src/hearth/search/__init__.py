"""SearXNG search, in three units; nothing is imported here, so a small helper costs nothing.

- `client.py`: `SearxngClient`, the cache, the augment hook, batch search and the public methods.
- `backend.py`: `SearxngBackend`, HTTP, the engine inventory, pacing and failure shaping.
- `listing.py`: `Listing`, fusion, comparison, deep order, the time window and page reads.
"""
