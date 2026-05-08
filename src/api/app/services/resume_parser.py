import re
from dataclasses import dataclass
from pathlib import Path

from docx import Document as DocxDocument
from pypdf import PdfReader


@dataclass
class ParsedResumeText:
    text: str


def parse_resume_text(path: Path) -> ParsedResumeText:
    text = extract_text(path)
    normalized = normalize_text(text)
    if len(normalized) < 80:
        raise ValueError(
            "The uploaded file has too little extractable text. "
            "Scanned resumes need OCR, which is out of scope for v1."
        )
    return ParsedResumeText(text=normalized)


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    if suffix == ".docx":
        document = DocxDocument(str(path))
        return "\n".join(paragraph.text for paragraph in document.paragraphs)
    raise ValueError("Only PDF and DOCX resumes are supported in v1.")


def normalize_text(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
