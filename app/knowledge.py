"""Knowledge base: split documents into chunks, store them, search them.

Lesson 7 (knowledge base), step 1. Your tasks, in order:

TODO 1  split_markdown(text: str, source: str) -> list[dict]
        Cut a markdown file into chunks, one per "## " heading. Each chunk is a dict:
        {"source": "returns.md", "title": "Opened tea", "text": "We cannot take back ..."}
        The "# " title line of the file is not a chunk. Skip empty chunks.
        Why chunks? The model should receive a small relevant piece, not the whole file.

TODO 2  a model KnowledgeChunk in app/models.py (id, source, title, text) and a migration
        (autogenerate, READ it, upgrade). Do NOT add search yet.

TODO 3  async def ingest(session, folder: Path) -> int
        Delete all old chunks, read every *.md in `folder`, insert the chunks, return how many.
        (Deleting first makes it safe to run again after you edit a document.)

Then step 2 (full-text search) comes with the next message.
"""

from pathlib import Path

from sqlalchemy import delete

from app.models import KnowledgeChunk


def split_markdown(text: str, source: str) -> list[dict]:
    """Split a markdown file into chunks, one per "## " heading. Return a list of dicts."""
    chunks: list[dict] = []
    title = ""
    current_text = []
    for line in text.splitlines():
        if line.startswith("## "):
            if current_text:
                chunks.append(
                    {"source": source, "title": title, "text": "\n".join(current_text).strip()}
                )
            title = line[3:].strip()
            current_text = []
        else:
            if title != "":
                current_text.append(line)
    if current_text:
        chunks.append({"source": source, "title": title, "text": "\n".join(current_text).strip()})
    return [chunk for chunk in chunks if chunk["text"]]


async def ingest(session, folder: Path) -> int:
    """Delete all old chunks, read every *.md in `folder`, insert the chunks, return how many."""

    # Delete all old chunks
    await session.execute(delete(KnowledgeChunk))

    count = 0
    for md_file in sorted(folder.glob("*.md")):
        text = md_file.read_text(encoding="utf-8")
        chunks = split_markdown(text, str(md_file.name))
        for chunk in chunks:
            new_chunk = KnowledgeChunk(**chunk)
            session.add(new_chunk)
            count += 1
    await session.commit()
    return count
