from io import BytesIO
from uuid import uuid4

from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from app.processing.office import process_docx


def test_docx_nested_tables_and_heading_levels():
    doc = Document()
    doc.add_heading("Root", level=1)
    doc.add_heading("Skipped level", level=3)
    doc.styles.add_style("Заголовок 2", WD_STYLE_TYPE.PARAGRAPH)
    doc.add_paragraph("Локальный заголовок", style="Заголовок 2")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Tax"
    table.cell(0, 1).text = "Rate"
    table.cell(1, 0).text = "VAT"
    table.cell(1, 1).text = "20%"
    nested = table.cell(1, 1).add_table(rows=1, cols=1)
    nested.cell(0, 0).text = "Nested amount"
    payload = BytesIO()
    doc.save(payload)

    result = process_docx(payload.getvalue(), uuid4())
    headings = [block for block in result.blocks if block.block_type == "heading"]
    assert [block.anchor.heading_level for block in headings] == [1, 3, 2]
    assert headings[1].anchor.section == ("Root", "Skipped level")
    assert headings[2].anchor.section == ("Root", "Локальный заголовок")
    rows = [block for block in result.blocks if block.block_type == "table_row"]
    assert rows[1].content == "Tax: VAT | Rate: 20% Nested amount"
    assert rows[1].anchor.section == headings[2].anchor.section
    result.validate()


def test_docx_empty_table_is_empty_document():
    import pytest

    from app.processing.errors import EmptyDocumentError

    doc = Document()
    doc.add_table(rows=2, cols=2)
    payload = BytesIO()
    doc.save(payload)
    with pytest.raises(EmptyDocumentError):
        process_docx(payload.getvalue(), uuid4())


def test_docx_empty_nested_table_is_empty_document():
    import pytest

    from app.processing.errors import EmptyDocumentError

    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).add_table(rows=2, cols=2)
    payload = BytesIO()
    doc.save(payload)
    with pytest.raises(EmptyDocumentError):
        process_docx(payload.getvalue(), uuid4())


def test_docx_skips_empty_rows_including_nested_rows():
    doc = Document()
    table = doc.add_table(rows=2, cols=2)
    table.cell(1, 0).text = "Content"
    table.cell(1, 1).add_table(rows=1, cols=2)
    payload = BytesIO()
    doc.save(payload)
    result = process_docx(payload.getvalue(), uuid4())
    assert [block.content for block in result.blocks] == ["Content | "]
