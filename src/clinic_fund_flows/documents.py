"""Draws a document's sections as Markdown and as PDF, so the two files cannot disagree."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from fpdf import FPDF

DISCLAIMER = (
    "Synthetic data. Fee, reserve and loan terms are illustrative assumptions. "
    "Not legal, tax or accounting advice. Not affiliated with or endorsed by any real company."
)


@dataclass(frozen=True)
class Section:
    title: str
    rows: list[list[str]]  # the first column is text, the rest are amounts
    header: list[str] = field(default_factory=list)
    note: str = ""
    total: bool = False  # draw the last row as a total
    bold: tuple[int, ...] = ()  # other rows to draw as totals

    def is_total(self, i: int) -> bool:
        return i in self.bold or (self.total and i == len(self.rows) - 1)


@dataclass(frozen=True)
class Document:
    title: str
    details: list[str]
    sections: list[Section]
    dated: date


def render_markdown(doc: Document) -> str:
    out = [f"# {doc.title}", "", *(f"{d}  " for d in doc.details), ""]
    for sec in doc.sections:
        out += [f"## {sec.title}", ""]
        if sec.rows or sec.header:
            width = len(sec.rows[0]) if sec.rows else len(sec.header)
            out += ["| " + " | ".join(sec.header or [" "] * width) + " |", "|---|" + "---:|" * (width - 1)]
            for i, row in enumerate(sec.rows):
                out.append("| " + " | ".join(f"**{c}**" if sec.is_total(i) and c else c for c in row) + " |")
            out.append("")
        out += [sec.note, ""] if sec.note else []
    return "\n".join([*out, "---", "", DISCLAIMER, ""])


def render_pdf(doc: Document, path: str | Path, landscape: bool = False) -> None:
    pdf = FPDF(orientation="landscape" if landscape else "portrait", format="Letter")
    # A fixed date, so the same input always gives the same file.
    pdf.set_creation_date(datetime(*doc.dated.timetuple()[:3], tzinfo=timezone.utc))
    pdf.set_title(doc.title)
    pdf.set_margins(16, 13)
    pdf.set_auto_page_break(True, margin=10)
    pdf.add_page()

    def text(content, size, style="", height=4.6, grey=0):
        pdf.set_font("Helvetica", style, size)
        pdf.set_text_color(grey)
        pdf.multi_cell(0, height, content, new_x="LMARGIN", new_y="NEXT")

    def table_row(cells, style="", rule=False):
        pdf.set_font("Helvetica", style, 8.5)
        pdf.set_text_color(0)
        amount = 24 if len(cells) > 2 else 34
        label = pdf.epw - amount * (len(cells) - 1) if len(cells) > 2 else 66
        pdf.set_draw_color(150)
        for i, cell in enumerate(cells):
            pdf.cell(label if i == 0 else amount, 4.5, cell, border="T" if rule else 0, align="L" if i == 0 else "R")
        pdf.ln()

    text(doc.title, 14, "B", 7)
    for line in doc.details:
        text(line, 8.5, grey=80)
    for sec in doc.sections:
        height = 8 + 4.5 * (len(sec.rows) + bool(sec.header))
        if landscape and pdf.get_y() + height > pdf.h - pdf.b_margin:
            pdf.add_page()  # keep a table on one page
        pdf.ln(2.6)
        text(sec.title, 10, "B", 5.4)
        if sec.header:
            table_row(sec.header, "B")
        for i, cells in enumerate(sec.rows):
            table_row(cells, "B" if sec.is_total(i) else "", rule=sec.is_total(i) or (i == 0 and bool(sec.header)))
        if sec.note:
            text(sec.note, 8.5)
    pdf.ln(3)
    text(DISCLAIMER, 7.5, "I", 3.8, 80)
    pdf.output(str(path))


def write(doc: Document, folder: Path, name: str, landscape: bool = False) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    markdown, pdf = folder / f"{name}.md", folder / f"{name}.pdf"
    markdown.write_text(render_markdown(doc), encoding="utf-8")
    render_pdf(doc, pdf, landscape)
    return [markdown, pdf]
