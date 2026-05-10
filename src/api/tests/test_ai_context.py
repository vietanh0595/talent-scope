import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import Base, ensure_sqlite_resume_columns
from app.main import (
    app,
    apply_extracted_profile,
    enrich_context_with_resume_profiles,
    get_current_user,
    get_db,
)
from app.models import ChatSession, Resume, SearchSession, User
from app.services.ai import format_chat_context
from app.services.profile_extractor import ExtractedProfile, ResumeAIContext
from app.services.resume_parser import ParsedResumeText


def full_ai_context(**overrides) -> dict:
    value = {
        "overview": "Built backend APIs and search tools for hiring teams.",
        "target_roles": ["Backend Engineer"],
        "core_skills": ["Python", "FastAPI"],
        "domain_experience": ["Recruiting software"],
        "notable_projects": ["Resume search platform"],
        "seniority_signals": ["Owned API design"],
        "potential_gaps": ["No cloud certification listed"],
    }
    value.update(overrides)
    return value


class AIContextModelTests(unittest.TestCase):
    def test_resume_ai_context_cleans_deduplicates_and_caps_lists(self) -> None:
        context = ResumeAIContext(
            overview="  Backend   engineer  ",
            target_roles=["API Engineer", "API Engineer", 7, "Platform Engineer", "Lead Engineer"],
            core_skills=["Python", "FastAPI", "SQL", "Docker", "AWS", "Angular", "Extra"],
            domain_experience=None,
            notable_projects=[" Search platform "],
            seniority_signals=["5 years", "Team lead"],
            potential_gaps=["", "No Kubernetes evidence"],
        )

        self.assertEqual(context.overview, "Backend engineer")
        self.assertEqual(context.target_roles, ["API Engineer", "Platform Engineer", "Lead Engineer"])
        self.assertEqual(context.core_skills, ["Python", "FastAPI", "SQL", "Docker", "AWS", "Angular"])
        self.assertEqual(context.domain_experience, [])
        self.assertEqual(context.notable_projects, ["Search platform"])
        self.assertEqual(context.potential_gaps, ["No Kubernetes evidence"])

    def test_extracted_profile_stores_ai_context(self) -> None:
        profile = ExtractedProfile(
            candidate_name=" Jane   Nguyen ",
            candidate_email=" jane@example.com ",
            candidate_phone=None,
            language="VI",
            skills=["Python", "Python", "FastAPI"],
            years_experience=" 5 years ",
            education="Computer Science",
            recent_roles=[" Backend Engineer ", "Backend Engineer"],
            summary=" Builds APIs. ",
            ai_context=full_ai_context(),
        )

        self.assertEqual(profile.candidate_name, "Jane Nguyen")
        self.assertEqual(profile.language, "vi")
        self.assertEqual(profile.skills, ["Python", "FastAPI"])
        self.assertEqual(profile.recent_roles, ["Backend Engineer"])
        self.assertEqual(profile.ai_context.core_skills, ["Python", "FastAPI"])


class ChatContextFormattingTests(unittest.TestCase):
    def test_format_chat_context_includes_cached_summary_and_separate_snippets(self) -> None:
        context = [
            {
                "resume_id": 1,
                "candidate_name": "Jane Nguyen",
                "role": "Backend Engineer",
                "language": "en",
                "skills": ["Python", "FastAPI", "SQL", "Docker", "AWS", "Angular", "Kubernetes"],
                "years_experience": "5 years",
                "education": "BS Computer Science",
                "file_url": "/api/resumes/1/file",
                "snippets": ["[Skills] Python FastAPI SQL", "[Experience] Built resume search."],
                "profile_context": full_ai_context(core_skills=["Python", "FastAPI", "SQL"]),
            }
        ]

        formatted = format_chat_context(context)

        self.assertIn("AI profile context summary:", formatted)
        self.assertIn("- Overview: Built backend APIs and search tools for hiring teams.", formatted)
        self.assertIn("Retrieved evidence snippets:", formatted)
        self.assertIn("- [Skills] Python FastAPI SQL", formatted)
        self.assertIn("- Education: BS Computer Science", formatted)
        self.assertNotIn("Kubernetes", formatted)

    def test_format_chat_context_falls_back_to_existing_metadata_and_limits_candidates(self) -> None:
        context = [
            {
                "resume_id": index,
                "candidate_name": f"Candidate {index}",
                "role": "Candidate profile",
                "skills": ["Python"],
                "years_experience": "3 years",
                "education": None,
                "file_url": f"/api/resumes/{index}/file",
                "snippets": [f"Evidence {index}"],
            }
            for index in range(1, 8)
        ]

        formatted = format_chat_context(context)

        self.assertIn("Candidate: Candidate 1", formatted)
        self.assertIn("- Extracted skills: Python", formatted)
        self.assertIn("- Years experience: 3 years", formatted)
        self.assertIn("Retrieved evidence snippets:", formatted)
        self.assertNotIn("Candidate: Candidate 7", formatted)


class SQLiteMigrationTests(unittest.TestCase):
    def test_existing_sqlite_resume_table_gets_ai_context_column(self) -> None:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE resumes (id INTEGER PRIMARY KEY)"))

            ensure_sqlite_resume_columns(engine)

            columns = {column["name"] for column in inspect(engine).get_columns("resumes")}
            self.assertIn("ai_context_json", columns)
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO resumes (id) VALUES (1)"))
                stored = connection.execute(text("SELECT ai_context_json FROM resumes WHERE id = 1")).scalar_one()
            self.assertEqual(stored, "{}")
        finally:
            engine.dispose()


class ChatContextServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.SessionLocal = sessionmaker(bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False)
        Base.metadata.create_all(bind=self.engine)
        self.current_user = self.create_user("recruiter@example.com")

        def override_get_db():
            db = self.SessionLocal()
            try:
                yield db
            finally:
                db.close()

        def override_current_user():
            return self.current_user

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = override_current_user

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()
        self.temp_dir.cleanup()

    def create_user(self, email: str) -> User:
        with self.SessionLocal() as db:
            user = User(email=email, password_salt="salt", password_hash="hash")
            db.add(user)
            db.commit()
            db.refresh(user)
            return user

    def create_resume(self, ai_context_json: str | None = "{}") -> Resume:
        with self.SessionLocal() as db:
            resume = Resume(
                owner_id=self.current_user.id,
                original_filename="jane.pdf",
                stored_path=str(Path(self.temp_dir.name) / "jane.pdf"),
                content_type="application/pdf",
                file_size=123,
                status="indexed",
                candidate_name="Jane Nguyen",
                skills_json=json.dumps(["Python", "FastAPI"]),
                years_experience="5 years",
                education="BS Computer Science",
                recent_roles_json=json.dumps(["Backend Engineer"]),
                summary="Backend engineer with search platform experience.",
                ai_context_json=ai_context_json,
            )
            db.add(resume)
            db.commit()
            db.refresh(resume)
            return resume

    def test_enrich_context_uses_cached_ai_context_when_present(self) -> None:
        resume = self.create_resume(ai_context_json=json.dumps(full_ai_context(overview="Cached rich context.")))
        with self.SessionLocal() as db:
            context = enrich_context_with_resume_profiles(
                [
                    {
                        "resume_id": resume.id,
                        "candidate_name": "Jane Nguyen",
                        "file_url": "/api/resumes/1/file",
                        "snippets": ["Python API work"],
                    }
                ],
                db,
            )

        self.assertEqual(context[0]["profile_context"]["overview"], "Cached rich context.")
        self.assertEqual(context[0]["profile_context"]["target_roles"], ["Backend Engineer"])

    def test_enrich_context_falls_back_for_old_resume_without_ai_context(self) -> None:
        resume = self.create_resume(ai_context_json="{}")
        with self.SessionLocal() as db:
            context = enrich_context_with_resume_profiles(
                [
                    {
                        "resume_id": resume.id,
                        "candidate_name": "Jane Nguyen",
                        "file_url": "/api/resumes/1/file",
                        "snippets": ["Python API work"],
                    }
                ],
                db,
            )

        self.assertEqual(context[0]["profile_context"]["overview"], "Backend engineer with search platform experience.")
        self.assertEqual(context[0]["profile_context"]["core_skills"], ["Python", "FastAPI"])
        self.assertEqual(context[0]["profile_context"]["seniority_signals"], ["5 years"])

    def test_chat_endpoint_enriches_old_search_session_context_without_changing_response_shape(self) -> None:
        resume = self.create_resume(ai_context_json="{}")
        results = [
            {
                "resume_id": resume.id,
                "candidate_name": "Jane Nguyen",
                "role": "Backend Engineer",
                "language": "en",
                "score": 91,
                "skills": ["Python", "FastAPI"],
                "years_experience": "5 years",
                "education": "BS Computer Science",
                "file_name": "jane.pdf",
                "file_url": f"/api/resumes/{resume.id}/file",
                "snippets": ["[Experience] Built APIs."],
                "match_reasons": ["Retrieved resume evidence is semantically close to the role prompt."],
            }
        ]
        with self.SessionLocal() as db:
            search_session = SearchSession(
                owner_id=self.current_user.id,
                query="backend engineer",
                top_k=5,
                result_ids_json=json.dumps([resume.id]),
                results_json=json.dumps(results),
            )
            db.add(search_session)
            db.commit()
            db.refresh(search_session)
            chat_session = ChatSession(
                owner_id=self.current_user.id,
                search_session_id=search_session.id,
                title="Resume search chat",
            )
            db.add(chat_session)
            db.commit()
            db.refresh(chat_session)
            chat_session_id = chat_session.id

        captured_context: list[dict] = []

        def fake_generate_answer(question: str, context: list[dict]) -> str:
            captured_context.extend(context)
            return "**Answer:** Jane is a fit."

        with patch("app.main.generate_chat_answer", side_effect=fake_generate_answer):
            response = TestClient(app).post(
                f"/api/chat/sessions/{chat_session_id}/messages",
                json={"message": "Is Jane a backend fit?"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body.keys()), {"user_message", "assistant_message"})
        self.assertEqual(body["assistant_message"]["content"], "**Answer:** Jane is a fit.")
        self.assertEqual(captured_context[0]["profile_context"]["core_skills"], ["Python", "FastAPI"])

    def test_apply_extracted_profile_stores_ai_context_json(self) -> None:
        resume = Resume(
            owner_id=self.current_user.id,
            original_filename="jane.pdf",
            stored_path="jane.pdf",
            content_type="application/pdf",
            status="processing",
        )
        profile = ExtractedProfile(
            candidate_name="Jane Nguyen",
            candidate_email="jane@example.com",
            candidate_phone=None,
            language="en",
            skills=["Python"],
            years_experience="5 years",
            education="BS Computer Science",
            recent_roles=["Backend Engineer"],
            summary="Backend engineer.",
            ai_context=full_ai_context(overview="Rich summary."),
        )

        apply_extracted_profile(resume, ParsedResumeText(text="Resume text"), profile)

        self.assertEqual(json.loads(resume.ai_context_json or "{}")["overview"], "Rich summary.")


if __name__ == "__main__":
    unittest.main()
