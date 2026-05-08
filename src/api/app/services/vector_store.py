from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings

from ..config import get_settings


@dataclass
class SearchHit:
    resume_id: int
    score: int
    snippets: list[str]


@dataclass
class ResumeTextChunk:
    content: str
    section: str | None = None
    section_title: str | None = None


@dataclass
class ResumeSection:
    section: str | None
    title: str | None
    lines: list[str]


MAX_HEADING_LENGTH = 64
# Canonical section names map to English and Vietnamese resume headings. The
# matcher normalizes accents, so aliases here cover both accented and unaccented
# extracted text, for example "Kỹ năng" and "Ky nang".
SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "summary": (
        "summary",
        "profile",
        "about me",
        "objective",
        "giới thiệu",
        "tóm tắt",
        "mục tiêu nghề nghiệp",
    ),
    "experience": (
        "experience",
        "work experience",
        "professional experience",
        "employment history",
        "kinh nghiệm",
        "kinh nghiệm làm việc",
        "quá trình công tác",
    ),
    "projects": (
        "projects",
        "project experience",
        "dự án",
        "kinh nghiệm dự án",
    ),
    "skills": (
        "skills",
        "key skills",
        "technical skills",
        "technologies",
        "frontend",
        "backend",
        "kỹ năng",
        "kỹ năng chuyên môn",
        "công nghệ",
    ),
    "education": (
        "education",
        "academic background",
        "học vấn",
        "giáo dục",
        "trình độ học vấn",
    ),
    "certifications": (
        "certifications",
        "certificates",
        "chứng chỉ",
        "chứng nhận",
    ),
    "languages": (
        "language",
        "languages",
        "ngôn ngữ",
        "ngoại ngữ",
    ),
    "contact": (
        "contact",
        "personal information",
        "thông tin cá nhân",
        "liên hệ",
    ),
}


def normalize_heading(value: str) -> str:
    """Normalize resume headings for accent-insensitive alias matching."""
    decomposed = unicodedata.normalize("NFD", value.strip().lower())
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    without_accents = without_accents.replace("đ", "d")
    without_punctuation = re.sub(r"[^a-z0-9+#.]+", " ", without_accents)
    return re.sub(r"\s+", " ", without_punctuation).strip()


SECTION_LOOKUP = {
    normalize_heading(alias): section
    for section, aliases in SECTION_ALIASES.items()
    for alias in aliases
}


@lru_cache
def get_embedding_function() -> OpenAIEmbeddings:
    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for resume embedding and search.")
    return OpenAIEmbeddings(
        model=settings.openai_embedding_model,
        openai_api_key=settings.openai_api_key,
    )


@lru_cache
def get_store() -> Chroma:
    settings = get_settings()
    settings.chroma_dir.mkdir(parents=True, exist_ok=True)
    return Chroma(
        collection_name="resumes",
        persist_directory=str(settings.chroma_dir),
        embedding_function=get_embedding_function(),
    )


def detect_section_heading(line: str) -> tuple[str, str] | None:
    """Return the canonical section and display title for a standalone heading."""
    candidate = line.strip()
    if not candidate:
        return None
    if len(candidate) > MAX_HEADING_LENGTH:
        return None

    stripped = candidate.rstrip(":：").strip()
    if not stripped:
        return None

    normalized = normalize_heading(stripped)
    section = SECTION_LOOKUP.get(normalized)
    if section is None:
        return None
    return section, stripped


def split_resume_sections(text: str) -> list[ResumeSection]:
    """Split resume text into detected sections without chunking the contents yet."""
    sections: list[ResumeSection] = []
    current = ResumeSection(section=None, title=None, lines=[])

    for line in text.splitlines():
        heading = detect_section_heading(line)
        if heading is not None:
            if current.lines:
                sections.append(current)
            section, title = heading
            current = ResumeSection(section=section, title=title, lines=[])
            continue
        current.lines.append(line)

    if current.lines:
        sections.append(current)
    return sections


def add_section_prefix(chunk: str, section_title: str | None) -> str:
    if section_title is None:
        return chunk
    return f"[{section_title}]\n{chunk}".strip()


def chunk_text_by_size(text: str) -> list[str]:
    """Chunk text with the original character-window and overlap behavior."""
    settings = get_settings()
    clean = text.strip()
    if not clean:
        return []
    if len(clean) <= settings.chunk_size:
        return [clean]

    chunks: list[str] = []
    start = 0
    while start < len(clean):
        end = min(start + settings.chunk_size, len(clean))
        window = clean[start:end]
        if end < len(clean):
            split_at = max(window.rfind("\n"), window.rfind(". "), window.rfind("; "))
            if split_at > settings.chunk_size * 0.55:
                end = start + split_at + 1
                window = clean[start:end]
        chunks.append(window.strip())
        if end >= len(clean):
            break
        start = max(0, end - settings.chunk_overlap)
    return [chunk for chunk in chunks if chunk]


def chunk_resume_text(text: str) -> list[ResumeTextChunk]:
    """Create searchable chunks, preserving section labels when headings are found."""
    clean = text.strip()
    if not clean:
        return []

    sections = split_resume_sections(clean)
    if not any(section.section for section in sections):
        return [ResumeTextChunk(content=chunk) for chunk in chunk_text_by_size(clean)]

    chunks: list[ResumeTextChunk] = []
    for section in sections:
        section_text = "\n".join(section.lines).strip()
        if not section_text:
            continue
        for chunk in chunk_text_by_size(section_text):
            chunks.append(
                ResumeTextChunk(
                    content=add_section_prefix(chunk, section.title),
                    section=section.section,
                    section_title=section.title,
                )
            )
    return chunks


def chunk_text(text: str) -> list[str]:
    """Public chunking API used by tests and callers that only need text."""
    return [chunk.content for chunk in chunk_resume_text(text)]


def index_resume(
    resume_id: int,
    text: str,
    candidate_name: str,
    language: str | None,
    original_filename: str,
    stored_path: str,
    skills: list[str],
) -> int:
    store = get_store()
    try:
        store._collection.delete(where={"resume_id": str(resume_id)})
    except Exception:
        pass

    chunks = chunk_resume_text(text)
    documents = [
        Document(
            page_content=chunk.content,
            metadata={
                "resume_id": str(resume_id),
                "chunk_index": str(index),
                "section": chunk.section or "unknown",
                "section_title": chunk.section_title or "unknown",
                "candidate_name": candidate_name,
                "language": language or "unknown",
                "original_filename": original_filename,
                "stored_path": stored_path,
                "skills": ", ".join(skills),
            },
        )
        for index, chunk in enumerate(chunks)
    ]
    ids = [f"resume-{resume_id}-chunk-{index}" for index in range(len(documents))]
    if documents:
        store.add_documents(documents, ids=ids)
    return len(documents)


def delete_resume_vectors(resume_id: int) -> None:
    try:
        get_store()._collection.delete(where={"resume_id": str(resume_id)})
    except Exception:
        pass


def search_vectors(query: str, fetch_k: int = 24) -> list[SearchHit]:
    rows = get_store().similarity_search_with_score(query, k=fetch_k)
    grouped: dict[int, SearchHit] = {}

    for document, distance in rows:
        raw_resume_id = document.metadata.get("resume_id")
        if raw_resume_id is None:
            continue
        resume_id = int(raw_resume_id)
        score = max(0, min(100, round(100 / (1 + float(distance)))))
        snippet = document.page_content.strip().replace("\n", " ")
        snippet = snippet[:420] + ("..." if len(snippet) > 420 else "")

        existing = grouped.get(resume_id)
        if existing is None:
            grouped[resume_id] = SearchHit(resume_id=resume_id, score=score, snippets=[snippet])
        else:
            existing.score = max(existing.score, score)
            if len(existing.snippets) < 3 and snippet not in existing.snippets:
                existing.snippets.append(snippet)

    return sorted(grouped.values(), key=lambda item: item.score, reverse=True)
