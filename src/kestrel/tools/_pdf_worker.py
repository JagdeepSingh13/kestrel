"""Bound the amount of PDF text returned to the model, including dense single pages."""

import logging
import sys

from pypdf import PdfReader

TEXT_LIMIT = 4800


def extract(path: str, start: int, count: int, offset: int) -> int:
    """Print a page-labelled excerpt or return a known error code without parser details."""
    with open(path, "rb") as stream:
        pdf = PdfReader(stream)
        if pdf.is_encrypted and not pdf.decrypt(""):
            return 2
        total = len(pdf.pages)
        if start > total:
            return 4
        print(f"{total} pages total")
        remaining = TEXT_LIMIT
        last = min(total, start + count - 1)
        for number in range(start, last + 1):
            text = pdf.pages[number - 1].extract_text().strip()
            if offset and offset >= len(text):
                return 5
            print(f"[Page {number}]")
            if not text:
                print("[No selectable text. A scan may need OCR.]")
                continue
            chunk = text[offset : offset + remaining]
            print(chunk)
            remaining -= len(chunk)
            if offset + len(chunk) < len(text):
                print(f"Continue with start_page={number}, offset={offset + len(chunk)}")
                return 0
            if remaining < 100:
                last = number
                break
            offset = 0
        if last < total:
            print(f"Continue with start_page={last + 1}")
    return 0


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        status = extract(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
    except Exception:
        status = 3
    sys.exit(status)
