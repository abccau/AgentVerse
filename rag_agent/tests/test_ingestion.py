"""Tests for document loading, validation, extraction, preprocessing, and chunking."""

from __future__ import annotations

import pytest

from rag_agent.ingestion.chunking import chunk_document
from rag_agent.ingestion.document_loader import DocumentValidationError, load_document_bytes
from rag_agent.ingestion.preprocessing import clean_query, clean_text
from rag_agent.ingestion.text_extractor import DocumentExtractionError, extract_segments
from rag_agent.tests.conftest import make_docx_bytes, make_pdf_bytes


def test_pdf_extraction_preserves_pages():
    pdf = make_pdf_bytes([
        "Employee Policy page one: annual leave is 20 days per year.",
        "Employee Policy page two: confidential records require manager approval.",
    ])
    doc = load_document_bytes("Employee_Policy.pdf", pdf, department="hr", access_level="internal")
    segments = extract_segments(doc)

    assert len(segments) == 2
    assert segments[0].page_number == 1
    assert "annual leave is 20 days" in segments[0].text
    assert segments[1].page_number == 2
    assert "confidential records" in segments[1].text


def test_docx_extraction_preserves_sections_and_tables():
    docx = make_docx_bytes(
        sections=[
            ("Access Control", "All confidential files require role-based clearance."),
            ("Data Retention", "Audit logs must be retained for 365 days."),
        ],
        table_rows=[["Level", "Approval"], ["Confidential", "Security Lead"]],
    )
    doc = load_document_bytes("Security_Guidelines.docx", docx, department="security")
    segments = extract_segments(doc)

    assert len(segments) == 2
    assert segments[0].section == "Access Control"
    assert segments[1].section == "Data Retention"
    assert "Confidential | Security Lead" in segments[1].text


def test_txt_md_csv_extraction():
    txt_doc = load_document_bytes("notes.txt", b"Plain   text\x00\n\n\n\nwith extra   spaces.")
    txt_segs = extract_segments(txt_doc)
    assert txt_segs[0].text == "Plain text\n\nwith extra spaces."

    md_doc = load_document_bytes("guide.md", b"# Setup\nInstall deps.\n\n## Run\nStart server.")
    md_segs = extract_segments(md_doc)
    assert len(md_segs) == 2
    assert md_segs[0].section == "Setup"
    assert md_segs[1].section == "Run"

    csv_doc = load_document_bytes("policy_matrix.csv", b"Policy,Owner,Days\nLeave,HR,20\nBackup,IT,90\n")
    csv_segs = extract_segments(csv_doc)
    assert len(csv_segs) == 1
    assert "Policy: Leave" in csv_segs[0].text
    assert csv_segs[0].section == "Rows 1-2"


def test_validation_rejects_bad_format_empty_and_oversized():
    with pytest.raises(DocumentValidationError, match="Unsupported file format"):
        load_document_bytes("script.exe", b"binary")

    with pytest.raises(DocumentValidationError, match="empty"):
        load_document_bytes("empty.txt", b"")

    with pytest.raises(DocumentValidationError, match="maximum allowed size"):
        load_document_bytes("big.txt", b"a" * 200, max_file_size_bytes=100)

    with pytest.raises(DocumentValidationError, match="access_level"):
        load_document_bytes("ok.txt", b"hello", access_level="top-secret")


def test_filename_traversal_sanitized():
    doc = load_document_bytes("../../etc/Employee Policy.txt", b"valid text")
    assert "/" not in doc.document_name
    assert ".." not in doc.document_name
    assert doc.document_name == "Employee Policy.txt"


def test_empty_whitespace_and_corrupt_pdf_raise_extraction_error():
    ws_doc = load_document_bytes("blank.txt", b"   \n\t  ")
    with pytest.raises(DocumentExtractionError, match="No readable text"):
        extract_segments(ws_doc)

    bad_pdf = load_document_bytes("corrupt.pdf", b"not actually a pdf")
    with pytest.raises(DocumentExtractionError, match="Failed to read PDF"):
        extract_segments(bad_pdf)


def test_preprocessing_fixes_hyphen_breaks_and_query_whitespace():
    assert clean_text("infor-\nmation\u200b   policy\r\n\r\n\r\nline 2") == "information policy\n\nline 2"
    assert clean_query("  What\tis   the   policy? \n ") == "What is the policy?"


def test_chunking_with_overlap_and_rich_metadata():
    long_text = " ".join(f"Sentence number {i} covers organizational policy rules." for i in range(40))
    doc = load_document_bytes("long.txt", long_text.encode("utf-8"), organization="acme", department="hr")
    segments = extract_segments(doc)
    chunks = chunk_document(doc, segments, chunk_size=260, chunk_overlap=60)

    assert len(chunks) >= 4
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    assert len({c.point_id for c in chunks}) == len(chunks)
    # Check overlap preserves shared text across consecutive chunks
    assert any(word in chunks[1].text for word in chunks[0].text.split()[-6:])
    payload = chunks[0].to_payload()
    for key in ("document_id", "document_name", "file_type", "chunk_id", "chunk_index", "source", "uploaded_at", "organization", "department", "access_level", "content_hash"):
        assert key in payload
