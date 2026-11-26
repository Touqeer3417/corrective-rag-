"""Materialise the evaluation corpus (text/markdown files + a generated PDF and DOCX).

The PDF and DOCX are generated at run time (no binaries are committed).  The PDF
is a small hand-written, valid PDF with one fact group per page so that
*page-level* citation correctness can be measured.
"""
import shutil
from pathlib import Path
from typing import List

CORPUS_DIR = Path(__file__).parent / "corpus"

HANDBOOK_PAGES: List[List[str]] = [
    [
        "Northwind Labs Employee Handbook",
        "",
        "Chapter 1 - Working hours and holidays",
        "Standard office hours are 08:30 to 17:30 from Monday to Friday.",
        "The company observes 13 public holidays per year and grants 2 floating holidays",
        "that employees may take on dates of their own choosing.",
        "The office is closed between 24 December and 1 January.",
    ],
    [
        "Chapter 2 - Benefits",
        "",
        "The company pays a pension contribution of 6 percent of gross salary and matches",
        "voluntary employee contributions up to a further 2 percent.",
        "Health insurance covers the employee fully and dependants at 50 percent.",
        "An annual learning budget of 1,500 euros is available to every employee.",
    ],
    [
        "Chapter 3 - Facilities and parking",
        "",
        "Visitor parking is limited to 2 hours and requires registration at the front desk.",
        "Employees may reserve one of the 40 underground parking spaces through the facilities portal.",
        "Bicycles are stored in the basement bike room; showers are located on the ground floor.",
    ],
    [
        "Chapter 4 - Performance and promotion",
        "",
        "Performance reviews take place twice a year, in June and in December.",
        "Promotion decisions are made once a year in the January calibration meeting.",
        "A salary review accompanies every promotion; the standard increase band is 4 to 8 percent.",
    ],
]

IT_SECURITY_PARAGRAPHS: List[str] = [
    "Northwind Labs - IT Security Policy",
    "Passwords must be at least 14 characters long and must not be reused across systems.",
    "Multi-factor authentication is mandatory for email, the VPN and all admin consoles.",
    "All laptops use full-disk encryption. USB mass storage devices are blocked by default.",
    "A lost or stolen device must be reported to the IT service desk within 2 hours.",
    "Suspected phishing emails are forwarded to the security team and then deleted.",
    "Software may only be installed from the approved company catalogue.",
    "Security patches on laptops are applied automatically within 7 days of release.",
]


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: List[List[str]]) -> bytes:
    """Build a minimal, valid multi-page PDF (Helvetica text only)."""
    objects: List[bytes] = []  # index i -> object number i + 1
    n_pages = len(pages)
    page_numbers = [4 + 2 * i for i in range(n_pages)]
    kids = " ".join(f"{n} 0 R" for n in page_numbers)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, lines in enumerate(pages):
        content_number = 5 + 2 * i
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_number} 0 R >>"
            ).encode()
        )
        stream = ["BT", "/F1 11 Tf", "50 740 Td", "16 TL"]
        for line in lines:
            stream.append(f"({_escape(line)}) Tj T*")
        stream.append("ET")
        body = "\n".join(stream).encode("latin-1", errors="replace")
        objects.append(b"<< /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(out)


def make_docx(paragraphs: List[str]) -> bytes:
    import io

    from docx import Document

    document = Document()
    document.add_heading(paragraphs[0], level=1)
    for text in paragraphs[1:]:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_corpus(target: Path) -> List[Path]:
    """Write every corpus document into ``target`` and return the paths."""
    target.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    for source in sorted(CORPUS_DIR.iterdir()):
        if source.suffix in {".md", ".txt"}:
            destination = target / source.name
            shutil.copyfile(source, destination)
            written.append(destination)
    pdf = target / "handbook.pdf"
    pdf.write_bytes(make_pdf(HANDBOOK_PAGES))
    docx = target / "it_security_policy.docx"
    docx.write_bytes(make_docx(IT_SECURITY_PARAGRAPHS))
    return written + [pdf, docx]
