import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.vector_store import chunk_resume_text, chunk_text, chunk_text_by_size


class ChunkTextTests(unittest.TestCase):
    def test_english_headings_split_into_section_chunks(self) -> None:
        text = """Summary
Backend developer with API experience.

Skills
Python, FastAPI, SQL

Experience
Built search services for hiring teams."""

        chunks = chunk_text(text)

        self.assertEqual(
            chunks,
            [
                "[Summary]\nBackend developer with API experience.",
                "[Skills]\nPython, FastAPI, SQL",
                "[Experience]\nBuilt search services for hiring teams.",
            ],
        )

    def test_vietnamese_accented_heading_is_detected(self) -> None:
        text = """Kỹ năng
Python, FastAPI, SQL

Kinh nghiệm
Xây dựng hệ thống tìm kiếm CV."""

        chunks = chunk_resume_text(text)

        self.assertEqual(chunks[0].section, "skills")
        self.assertEqual(chunks[0].section_title, "Kỹ năng")
        self.assertEqual(chunks[0].content, "[Kỹ năng]\nPython, FastAPI, SQL")
        self.assertEqual(chunks[1].section, "experience")

    def test_vietnamese_unaccented_heading_is_detected(self) -> None:
        text = """Ky nang:
Python, FastAPI, SQL

Trinh do hoc van
Bachelor of Computer Science"""

        chunks = chunk_resume_text(text)

        self.assertEqual(chunks[0].section, "skills")
        self.assertEqual(chunks[0].section_title, "Ky nang")
        self.assertEqual(chunks[1].section, "education")
        self.assertEqual(chunks[1].section_title, "Trinh do hoc van")

    def test_mixed_english_and_vietnamese_resume_works(self) -> None:
        text = """About me
Full-stack developer.

Dự án
Built an internal analytics dashboard.

Languages
English, Vietnamese"""

        chunks = chunk_resume_text(text)

        self.assertEqual([chunk.section for chunk in chunks], ["summary", "projects", "languages"])
        self.assertEqual(chunks[1].content, "[Dự án]\nBuilt an internal analytics dashboard.")

    def test_no_heading_text_uses_size_based_fallback(self) -> None:
        text = "Plain resume text without recognized headings. " * 80

        self.assertEqual(chunk_text(text), chunk_text_by_size(text))
        self.assertFalse(any(chunk.startswith("[") for chunk in chunk_text(text)))

    def test_oversized_sections_do_not_merge_across_sections(self) -> None:
        skills = "Python FastAPI SQL. " * 90
        experience = "Built APIs and search tools. " * 90
        text = f"""Skills
{skills}

Experience
{experience}"""

        chunks = chunk_resume_text(text)

        self.assertGreater(len([chunk for chunk in chunks if chunk.section == "skills"]), 1)
        self.assertGreater(len([chunk for chunk in chunks if chunk.section == "experience"]), 1)
        self.assertTrue(all(chunk.content.startswith("[Skills]") for chunk in chunks if chunk.section == "skills"))
        self.assertTrue(
            all(chunk.content.startswith("[Experience]") for chunk in chunks if chunk.section == "experience")
        )
        self.assertFalse(any(chunk.section == "skills" and "[Experience]" in chunk.content for chunk in chunks))


if __name__ == "__main__":
    unittest.main()
