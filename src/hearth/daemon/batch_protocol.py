"""The existing JSON batch array and an opt-in stream carrying indexed documents."""

from pydantic import TypeAdapter

from hearth.models import Document

BATCH_MEDIA = "application/x-ndjson"
BATCH_LIMIT_S = 120
BATCH_REPLY_TIMEOUT_S = 130
BATCH_ROW = TypeAdapter(tuple[int, Document])
