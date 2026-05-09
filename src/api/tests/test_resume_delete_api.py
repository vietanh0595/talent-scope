import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import Base
from app.main import app, get_current_user, get_db
from app.models import Resume, User


class ResumeDeleteApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.upload_dir = Path(self.temp_dir.name)
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.SessionLocal = sessionmaker(bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False)
        Base.metadata.create_all(bind=self.engine)

        self.deleted_vector_ids: list[int] = []
        self.vector_patch = patch("app.main.delete_resume_vectors", side_effect=self.deleted_vector_ids.append)
        self.vector_patch.start()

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
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.vector_patch.stop()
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

    def create_resume(self, owner_id: int, filename: str) -> tuple[int, Path]:
        stored_path = self.upload_dir / filename
        stored_path.write_text("resume text", encoding="utf-8")
        with self.SessionLocal() as db:
            resume = Resume(
                owner_id=owner_id,
                original_filename=filename,
                stored_path=str(stored_path),
                content_type="application/pdf",
                file_size=stored_path.stat().st_size,
                status="indexed",
            )
            db.add(resume)
            db.commit()
            db.refresh(resume)
            return resume.id, stored_path

    def assert_resume_exists(self, resume_id: int, stored_path: Path) -> None:
        with self.SessionLocal() as db:
            self.assertIsNotNone(db.get(Resume, resume_id))
        self.assertTrue(stored_path.exists())

    def assert_resume_deleted(self, resume_id: int, stored_path: Path) -> None:
        with self.SessionLocal() as db:
            self.assertIsNone(db.get(Resume, resume_id))
        self.assertFalse(stored_path.exists())

    def test_single_delete_removes_record_file_vectors_and_list_entry(self) -> None:
        resume_id, stored_path = self.create_resume(self.current_user.id, "single.pdf")

        response = self.client.delete(f"/api/resumes/{resume_id}")

        self.assertEqual(response.status_code, 204)
        self.assert_resume_deleted(resume_id, stored_path)
        self.assertEqual(self.deleted_vector_ids, [resume_id])
        list_response = self.client.get("/api/resumes")
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.json(), [])

    def test_bulk_delete_removes_current_user_records_files_and_vectors(self) -> None:
        first_id, first_path = self.create_resume(self.current_user.id, "first.pdf")
        second_id, second_path = self.create_resume(self.current_user.id, "second.pdf")
        other_user = self.create_user("other@example.com")
        other_id, other_path = self.create_resume(other_user.id, "other.pdf")

        response = self.client.post("/api/resumes/bulk-delete", json={"resume_ids": [first_id, second_id]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"deleted_ids": [first_id, second_id]})
        self.assert_resume_deleted(first_id, first_path)
        self.assert_resume_deleted(second_id, second_path)
        self.assert_resume_exists(other_id, other_path)
        self.assertEqual(self.deleted_vector_ids, [first_id, second_id])
        list_response = self.client.get("/api/resumes")
        self.assertEqual([item["id"] for item in list_response.json()], [])

    def test_bulk_delete_with_other_users_resume_returns_404_and_deletes_none(self) -> None:
        resume_id, stored_path = self.create_resume(self.current_user.id, "owned.pdf")
        other_user = self.create_user("other@example.com")
        other_id, other_path = self.create_resume(other_user.id, "other.pdf")

        response = self.client.post("/api/resumes/bulk-delete", json={"resume_ids": [resume_id, other_id]})

        self.assertEqual(response.status_code, 404)
        self.assert_resume_exists(resume_id, stored_path)
        self.assert_resume_exists(other_id, other_path)
        self.assertEqual(self.deleted_vector_ids, [])

    def test_bulk_delete_with_missing_resume_returns_404_and_deletes_none(self) -> None:
        resume_id, stored_path = self.create_resume(self.current_user.id, "owned.pdf")

        response = self.client.post("/api/resumes/bulk-delete", json={"resume_ids": [resume_id, 999_999]})

        self.assertEqual(response.status_code, 404)
        self.assert_resume_exists(resume_id, stored_path)
        self.assertEqual(self.deleted_vector_ids, [])


if __name__ == "__main__":
    unittest.main()
