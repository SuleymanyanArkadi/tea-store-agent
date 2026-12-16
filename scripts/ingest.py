"""Load the documents from knowledge/ into the database.

Run from the project root:  uv run python -m scripts.ingest
Run it again after you edit a document: it replaces everything, so no duplicates.
With --if-empty it does nothing when the database already has documents (used by Docker
on every start, so it never wipes documents added later through the API).
"""

import asyncio
import sys
from pathlib import Path

from sqlalchemy import func, select

from app.db import SessionLocal
from app.knowledge import ingest
from app.models import KnowledgeChunk

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"


async def main() -> None:
    async with SessionLocal() as session:
        if "--if-empty" in sys.argv:
            existing = await session.scalar(select(func.count()).select_from(KnowledgeChunk))
            if existing:
                print(f"Knowledge base already has {existing} chunks, nothing to do")
                return
        count = await ingest(session, KNOWLEDGE_DIR)
    print(f"Loaded {count} chunks from {KNOWLEDGE_DIR}")


if __name__ == "__main__":
    asyncio.run(main())
