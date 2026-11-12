import logging

from pypdf import PdfReader

from app.tailoring.bullet_selector import select_bullets_for_job
from app.tailoring.pdf_generator import _pdf_safe, generate_resume_pdf


def test_pdf_safe_replaces_unrenderable_glyphs():
    assert _pdf_safe("Planner → Researcher") == "Planner -> Researcher"
    assert _pdf_safe("café – ok") == "café – ok"   # cp1252 chars kept
    assert _pdf_safe("emoji \U0001F600") == "emoji ?"


def test_generated_pdf_has_clean_contact_line_and_no_missing_glyph_warning(tmp_path, caplog):
    sections = select_bullets_for_job(["python", "fastapi", "llm"])
    rewritten = {b["id"]: b["text"] for sec in sections.values() for e in sec for b in e["bullets"]}
    out = tmp_path / "r.pdf"
    with caplog.at_level(logging.WARNING):
        generate_resume_pdf(sections, rewritten, str(out))

    assert not [r for r in caplog.records if "can draw" in r.getMessage()]
    text = "".join(page.extract_text() for page in PdfReader(str(out)).pages)
    assert "me@example.com" in text
    assert "| LinkedIn" not in text and "LinkedIn" not in text.split("\n")[1]  # placeholder not printed
