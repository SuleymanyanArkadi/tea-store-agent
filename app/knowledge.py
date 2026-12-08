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
