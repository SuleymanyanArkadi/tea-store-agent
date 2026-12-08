"""Load the documents from knowledge/ into the database.

Run from the project root:  uv run python -m scripts.ingest
Run it again after you edit a document: it replaces everything, so no duplicates.
"""

import asyncio
from pathlib import Path

from app.db import SessionLocal
from app.knowledge import ingest

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"


async def main() -> None:
    async with SessionLocal() as session:
        count = await ingest(session, KNOWLEDGE_DIR)
    print(f"Loaded {count} chunks from {KNOWLEDGE_DIR}")


if __name__ == "__main__":
    asyncio.run(main())
