from app.rag.chunk import chunk_markdown


def test_headings_become_the_path():
    for text, paths in [
        ("# Refund timelines\n\nRefunds take 5-7 days.", ["Refund timelines"]),
        ("# Refunds\n\nIntro.\n\n## Timelines\n\nDetails.", ["Refunds", "Refunds > Timelines"]),
        ("# A\n\nbody a\n\n# B\n\nbody b", ["A", "B"]),
        ("Just a paragraph with no heading.", [None]),
        ("   \n\n  ", []),
    ]:
        assert [c.heading_path for c in chunk_markdown(text)] == paths, text
    [chunk] = chunk_markdown("# Refund timelines\n\nRefunds take 5-7 days.")
    assert "Refund timelines" in chunk.content and "5-7 days" in chunk.content


def test_a_long_section_is_split_with_an_overlap():
    first, second, *_ = chunk_markdown("# Long\n\n" + " ".join(f"word{i}" for i in range(1200)))
    shared = set(first.content.split()) & set(second.content.split())
    assert any(word.startswith("word") for word in shared)
