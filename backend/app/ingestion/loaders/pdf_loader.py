"""Memory-efficient PDF document loader using pdfplumber."""

from pathlib import Path
from typing import List, Tuple

import pdfplumber

from app.config import get_settings
from app.core.logging import get_logger
from app.core.exceptions import IngestionError


logger = get_logger("ingestion.pdf")


def load_pdf(file_path: str) -> Tuple[str, List[dict]]:
    """
    Load PDF and return extracted text with lightweight page metadata.

    Important:
    - Does NOT extract tables automatically.
    - Keeps metadata lightweight for large PDFs.
    - Suitable for low-memory production environments.
    """

    try:
        full_text_parts: List[str] = []
        pages_metadata: List[dict] = []

        with pdfplumber.open(file_path) as pdf:
            total_pages = len(pdf.pages)
            max_pages = get_settings().max_pdf_pages
            if total_pages > max_pages:
                raise IngestionError(f"The PDF has {total_pages} pages; the limit is {max_pages}.")

            logger.info(
                f"Starting PDF extraction: {Path(file_path).name}, "
                f"{total_pages} pages"
            )

            for page_number, page in enumerate(pdf.pages, start=1):
                text = page.extract_text() or ""

                if text.strip():
                    full_text_parts.append(text)

                # Keep metadata very small.
                # Do NOT run page.extract_tables() here.
                pages_metadata.append(
                    {
                        "page_number": page_number,
                        # reference to the string already held in full_text_parts (no extra
                        # memory); lets the parser map chunks to their exact page
                        "text": text,
                    }
                )

                if page_number % 10 == 0 or page_number == total_pages:
                    logger.info(
                        f"PDF extraction progress: "
                        f"{page_number}/{total_pages} pages"
                    )

        full_text = "\n\n".join(full_text_parts)

        logger.info(
            f"Loaded PDF: {Path(file_path).name}, "
            f"{total_pages} pages, "
            f"{len(full_text)} characters"
        )

        return full_text, pages_metadata

    except IngestionError:
        raise
    except Exception as e:
        logger.exception("Failed to load PDF %s", Path(file_path).name)
        # The message is shown to users: no server paths, no library internals.
        raise IngestionError("The PDF could not be read (it may be corrupt or encrypted).") from e