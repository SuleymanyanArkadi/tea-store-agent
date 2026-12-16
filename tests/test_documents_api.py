"""POST /documents and GET /jobs through the real app, real database, real worker function.

Needs `jobs` empty (else skip). Cleans its own jobs and the chunks of 'test-upload.md'.
"""

import asyncio

import httpx
import pytest
from sqlalchemy import delete, func, select, text

from app.config import settings
from app.db import SessionLocal, engine
from app.main import app
from app.models import Job, KnowledgeChunk
from app.worker import process_one

SOURCE = "test-upload.md"
DOC = "# Test\n\n## First\nAlpha text.\n\n## Second\nBeta text.\n"
ADMIN = {"X-Admin-Key": "test-admin"}


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


def api():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "admin_key", "test-admin")
    monkeypatch.setattr(settings, "api_key", "test-bot")

    async def jobs_count():
        async with SessionLocal() as s:
            return (await s.execute(text("SELECT count(*) FROM jobs"))).scalar_one()

    if run(jobs_count()) != 0:
        pytest.skip("jobs table is not empty")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Job))
            await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.source == SOURCE))
            await s.commit()

    run(clean())


async def _chunks() -> int:
    async with SessionLocal() as s:
        return (
            await s.execute(
                select(func.count())
                .select_from(KnowledgeChunk)
                .where(KnowledgeChunk.source == SOURCE)
            )
        ).scalar_one()


def test_no_key_and_the_bot_key_are_refused():
    async def go():
        async with api() as c:
            body = {"filename": SOURCE, "content": DOC}
            assert (await c.post("/documents", json=body)).status_code == 401
            # the key the Telegram bot has must NOT open document management
            assert (
                await c.post("/documents", json=body, headers={"X-API-Key": "test-bot"})
            ).status_code == 401
            assert (
                await c.post("/documents", json=body, headers={"X-Admin-Key": "wrong"})
            ).status_code == 401
            assert (await c.get("/jobs/1")).status_code == 401

    run(go())


def test_empty_admin_key_in_settings_closes_the_door(monkeypatch):
    monkeypatch.setattr(settings, "admin_key", "")

    async def go():
        async with api() as c:
            r = await c.post(
                "/documents", json={"filename": SOURCE, "content": DOC}, headers={"X-Admin-Key": ""}
            )
            assert r.status_code == 401

    run(go())


@pytest.mark.parametrize(
    "filename", ["../secret.md", "sub/dir.md", "notes.txt", "UPPER.md", "no-extension", ".md"]
)
def test_bad_filenames_are_rejected(filename):
    async def go():
        async with api() as c:
            r = await c.post(
                "/documents", json={"filename": filename, "content": DOC}, headers=ADMIN
            )
            assert r.status_code == 422

    run(go())


def test_empty_and_huge_content_are_rejected():
    async def go():
        async with api() as c:
            for content in ("", "x" * 100_001):
                r = await c.post(
                    "/documents", json={"filename": SOURCE, "content": content}, headers=ADMIN
                )
                assert r.status_code == 422

    run(go())


def test_upload_answers_202_and_the_worker_does_the_rest():
    async def go():
        async with api() as c:
            r = await c.post("/documents", json={"filename": SOURCE, "content": DOC}, headers=ADMIN)
            assert r.status_code == 202
            job_id = r.json()["job_id"]
            assert (await _chunks()) == 0  # nothing happened yet: the work is in the queue
            status = (await c.get(f"/jobs/{job_id}", headers=ADMIN)).json()
            assert status["status"] == "pending"

            assert await process_one() is True  # what the worker does
            assert (await _chunks()) == 2
            status = (await c.get(f"/jobs/{job_id}", headers=ADMIN)).json()
            assert (status["status"], status["attempts"]) == ("done", 1)

    run(go())


def test_uploading_the_same_document_twice_does_not_duplicate_chunks():
    async def go():
        async with api() as c:
            for _ in range(2):
                await c.post("/documents", json={"filename": SOURCE, "content": DOC}, headers=ADMIN)
                await process_one()
            assert (await _chunks()) == 2

    run(go())


def test_unknown_job_is_404():
    async def go():
        async with api() as c:
            assert (await c.get("/jobs/999999", headers=ADMIN)).status_code == 404

    run(go())
