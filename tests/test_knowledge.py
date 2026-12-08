"""Tests for split_markdown: a pure function, so no database and no fakes are needed."""

from app.knowledge import split_markdown

DOC = """# Returns and refunds

## Return window
You can return an unopened package within 14 days.

## Opened tea
We cannot take back opened tea.
"""


def test_one_chunk_per_heading():
    chunks = split_markdown(DOC, "returns.md")
    assert [c["title"] for c in chunks] == ["Return window", "Opened tea"]


def test_file_title_line_is_not_a_chunk():
    chunks = split_markdown(DOC, "returns.md")
    assert all("Returns and refunds" not in c["title"] + c["text"] for c in chunks)


def test_chunk_has_source_and_trimmed_text():
    first = split_markdown(DOC, "returns.md")[0]
    assert first == {
        "source": "returns.md",
        "title": "Return window",
        "text": "You can return an unopened package within 14 days.",
    }


def test_heading_without_text_is_skipped():
    text = "## Empty\n\n## Full\nSome text.\n"
    assert [c["title"] for c in split_markdown(text, "x.md")] == ["Full"]


def test_text_before_the_first_heading_is_ignored():
    text = "# Title\nIntro line.\n\n## Part\nBody.\n"
    chunks = split_markdown(text, "x.md")
    assert len(chunks) == 1
    assert "Intro" not in chunks[0]["text"]


def test_deeper_headings_stay_inside_the_chunk():
    text = "## Part\nBody.\n### Detail\nMore.\n"
    chunks = split_markdown(text, "x.md")
    assert len(chunks) == 1
    assert "### Detail" in chunks[0]["text"]


def test_file_without_headings_gives_no_chunks():
    assert split_markdown("# Only a title\nSome text.\n", "x.md") == []


def test_lists_keep_their_line_breaks():
    text = "## Times\n- Armenia: 5 days\n- Germany: 3 days\n"
    assert split_markdown(text, "x.md")[0]["text"] == "- Armenia: 5 days\n- Germany: 3 days"
