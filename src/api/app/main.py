import json
import re
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from .auth import create_access_token, get_current_user, hash_password, verify_password
from .config import get_settings
from .db import get_db, init_db
from .models import ChatMessage, ChatSession, Resume, SearchSession, User
from .schemas import (
    AuthRequest,
    AuthResponse,
    ChatMessageCreate,
    ChatMessageRead,
    ChatResponse,
    ChatSessionCreate,
    ChatSessionRead,
    Citation,
    ResumeBulkDeleteRequest,
    ResumeBulkDeleteResponse,
    ResumeRead,
    SearchRequest,
    SearchResponse,
    SearchResult,
    UserRead,
)
from .services.ai import generate_chat_answer
from .services.profile_extractor import ExtractedProfile, extract_profile_with_ai
from .services.resume_parser import ParsedResumeText, parse_resume_text
from .services.vector_store import delete_resume_vectors, index_resume, search_vectors


settings = get_settings()
app = FastAPI(title=settings.app_name)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def json_loads(value: str | None, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def json_dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def safe_filename(filename: str) -> str:
    stem = Path(filename).stem or "resume"
    suffix = Path(filename).suffix.lower()
    clean_stem = re.sub(r"[^a-zA-Z0-9._-]+", "-", stem).strip("-")[:80] or "resume"
    return f"{clean_stem}{suffix}"


def resume_to_read(resume: Resume) -> ResumeRead:
    return ResumeRead(
        id=resume.id,
        original_filename=resume.original_filename,
        status=resume.status,
        error_message=resume.error_message,
        language=resume.language,
        candidate_name=resume.candidate_name,
        candidate_email=resume.candidate_email,
        candidate_phone=resume.candidate_phone,
        skills=json_loads(resume.skills_json, []),
        years_experience=resume.years_experience,
        education=resume.education,
        recent_roles=json_loads(resume.recent_roles_json, []),
        summary=resume.summary,
        file_url=f"/api/resumes/{resume.id}/file",
        created_at=resume.created_at,
    )


def build_match_reasons(query: str, resume: Resume, snippets: list[str]) -> list[str]:
    skills = json_loads(resume.skills_json, [])
    matched_skills = [skill for skill in skills if skill.lower() in query.lower()]
    reasons = []
    if matched_skills:
        reasons.append(f"Matched requested skills: {', '.join(matched_skills[:6])}.")
    if resume.years_experience:
        reasons.append(f"Profile indicates {resume.years_experience} of experience.")
    if snippets:
        reasons.append("Retrieved resume evidence is semantically close to the role prompt.")
    if not reasons:
        reasons.append("Candidate was retrieved by vector similarity against the job prompt.")
    return reasons


def hit_to_result(hit, query: str, db: Session) -> SearchResult | None:
    resume = db.get(Resume, hit.resume_id)
    if resume is None or resume.status != "indexed":
        return None
    recent_roles = json_loads(resume.recent_roles_json, [])
    candidate_name = resume.candidate_name or Path(resume.original_filename).stem
    return SearchResult(
        resume_id=resume.id,
        candidate_name=candidate_name,
        role=recent_roles[0] if recent_roles else "Candidate profile",
        language=resume.language,
        score=hit.score,
        skills=json_loads(resume.skills_json, []),
        years_experience=resume.years_experience,
        education=resume.education,
        file_name=resume.original_filename,
        file_url=f"/api/resumes/{resume.id}/file",
        snippets=hit.snippets,
        match_reasons=build_match_reasons(query, resume, hit.snippets),
    )


def citations_from_results(results: list[dict]) -> list[Citation]:
    return [
        Citation(
            resume_id=item["resume_id"],
            candidate_name=item["candidate_name"],
            file_url=item["file_url"],
        )
        for item in results[:4]
    ]


def _as_string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        normalized = " ".join(item.split()).strip()
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
    return cleaned


def _has_profile_context(value: dict) -> bool:
    if not isinstance(value, dict):
        return False
    if isinstance(value.get("overview"), str) and value["overview"].strip():
        return True
    return any(
        _as_string_list(value.get(field))
        for field in (
            "target_roles",
            "core_skills",
            "domain_experience",
            "notable_projects",
            "seniority_signals",
            "potential_gaps",
        )
    )


def fallback_profile_context_from_result(item: dict) -> dict:
    role = item.get("role")
    target_roles = [role] if isinstance(role, str) and role and role != "Candidate profile" else []
    years_experience = item.get("years_experience")
    seniority_signals = [years_experience] if isinstance(years_experience, str) and years_experience else []
    return {
        "overview": item.get("summary") if isinstance(item.get("summary"), str) else None,
        "target_roles": target_roles,
        "core_skills": _as_string_list(item.get("skills"))[:6],
        "domain_experience": [],
        "notable_projects": [],
        "seniority_signals": seniority_signals,
        "potential_gaps": [],
    }


def profile_context_for_resume(resume: Resume, item: dict) -> dict:
    cached_context = json_loads(resume.ai_context_json, {})
    if isinstance(cached_context, dict) and _has_profile_context(cached_context):
        return cached_context

    recent_roles = json_loads(resume.recent_roles_json, [])
    skills = json_loads(resume.skills_json, [])
    seniority_signals = [resume.years_experience] if resume.years_experience else []
    return {
        "overview": resume.summary,
        "target_roles": _as_string_list(recent_roles)[:6],
        "core_skills": _as_string_list(skills)[:6],
        "domain_experience": [],
        "notable_projects": [],
        "seniority_signals": seniority_signals,
        "potential_gaps": [],
    } if resume.summary or recent_roles or skills or seniority_signals else fallback_profile_context_from_result(item)


def enrich_context_with_resume_profiles(context: list[dict], db: Session) -> list[dict]:
    enriched: list[dict] = []
    for item in context:
        enriched_item = dict(item)
        resume_id = enriched_item.get("resume_id")
        resume = db.get(Resume, resume_id) if isinstance(resume_id, int) else None
        if resume is None and isinstance(resume_id, str) and resume_id.isdigit():
            resume = db.get(Resume, int(resume_id))

        if resume is not None:
            enriched_item["profile_context"] = profile_context_for_resume(resume, enriched_item)
            if not enriched_item.get("skills"):
                enriched_item["skills"] = json_loads(resume.skills_json, [])
            if not enriched_item.get("years_experience"):
                enriched_item["years_experience"] = resume.years_experience
            if not enriched_item.get("education"):
                enriched_item["education"] = resume.education
        else:
            enriched_item["profile_context"] = fallback_profile_context_from_result(enriched_item)
        enriched.append(enriched_item)
    return enriched


def apply_extracted_profile(resume: Resume, parsed_text: ParsedResumeText, profile: ExtractedProfile) -> None:
    resume.extracted_text = parsed_text.text
    resume.language = profile.language
    resume.candidate_name = profile.candidate_name
    resume.candidate_email = profile.candidate_email
    resume.candidate_phone = profile.candidate_phone
    resume.skills_json = json_dumps(profile.skills)
    resume.years_experience = profile.years_experience
    resume.education = profile.education
    resume.recent_roles_json = json_dumps(profile.recent_roles)
    resume.summary = profile.summary
    resume.ai_context_json = json_dumps(profile.ai_context.model_dump())
    resume.error_message = None


def extract_and_index_resume(resume: Resume) -> None:
    parsed_text = parse_resume_text(Path(resume.stored_path))
    profile = extract_profile_with_ai(parsed_text.text)
    apply_extracted_profile(resume, parsed_text, profile)
    delete_resume_vectors(resume.id)
    index_resume(
        resume_id=resume.id,
        text=parsed_text.text,
        candidate_name=profile.candidate_name or resume.original_filename,
        language=profile.language,
        original_filename=resume.original_filename,
        stored_path=resume.stored_path,
        skills=profile.skills,
    )
    resume.status = "indexed"
    resume.error_message = None


def delete_resume_record(resume: Resume, db: Session) -> None:
    delete_resume_vectors(resume.id)
    path = Path(resume.stored_path)
    if path.exists() and path.is_file():
        path.unlink()
    db.delete(resume)


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "openai_configured": bool(settings.openai_api_key),
        "embedding_model": settings.openai_embedding_model,
        "chat_model": settings.openai_chat_model,
    }


@app.post("/api/auth/register", response_model=AuthResponse)
def register(payload: AuthRequest, db: Annotated[Session, Depends(get_db)]) -> AuthResponse:
    email = payload.email.lower()
    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already registered")
    salt, digest = hash_password(payload.password)
    user = User(email=email, password_salt=salt, password_hash=digest)
    db.add(user)
    db.commit()
    db.refresh(user)
    return AuthResponse(access_token=create_access_token(user), user=user)


@app.post("/api/auth/login", response_model=AuthResponse)
def login(payload: AuthRequest, db: Annotated[Session, Depends(get_db)]) -> AuthResponse:
    user = db.query(User).filter(User.email == payload.email.lower()).first()
    if user is None or not verify_password(payload.password, user.password_salt, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    return AuthResponse(access_token=create_access_token(user), user=user)


@app.get("/api/me", response_model=UserRead)
def me(current_user: Annotated[User, Depends(get_current_user)]):
    return current_user


@app.post("/api/resumes", response_model=ResumeRead)
async def upload_resume(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile = File(...),
) -> ResumeRead:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".pdf", ".docx"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only PDF and DOCX resumes are supported.")

    resume = Resume(
        owner_id=current_user.id,
        original_filename=file.filename or "resume",
        stored_path="",
        content_type=file.content_type or "application/octet-stream",
        status="processing",
    )
    db.add(resume)
    db.commit()
    db.refresh(resume)

    stored_name = f"{resume.id}-{safe_filename(resume.original_filename)}"
    stored_path = settings.upload_dir / stored_name
    size = 0
    with stored_path.open("wb") as output:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_mb * 1024 * 1024:
                output.close()
                stored_path.unlink(missing_ok=True)
                db.delete(resume)
                db.commit()
                raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Resume file is too large.")
            output.write(chunk)

    resume.stored_path = str(stored_path)
    resume.file_size = size

    try:
        extract_and_index_resume(resume)
        db.commit()
    except Exception as exc:
        delete_resume_vectors(resume.id)
        resume.status = "failed"
        resume.error_message = str(exc)
        db.commit()

    db.refresh(resume)
    return resume_to_read(resume)


@app.get("/api/resumes", response_model=list[ResumeRead])
def list_resumes(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[ResumeRead]:
    resumes = (
        db.query(Resume)
        .filter(Resume.owner_id == current_user.id)
        .order_by(Resume.created_at.desc())
        .all()
    )
    return [resume_to_read(resume) for resume in resumes]


@app.get("/api/resumes/{resume_id}", response_model=ResumeRead)
def get_resume(
    resume_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ResumeRead:
    resume = db.get(Resume, resume_id)
    if resume is None or resume.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resume not found")
    return resume_to_read(resume)


@app.post("/api/resumes/bulk-delete", response_model=ResumeBulkDeleteResponse)
def bulk_delete_resumes(
    payload: ResumeBulkDeleteRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ResumeBulkDeleteResponse:
    resume_ids = list(dict.fromkeys(payload.resume_ids))
    resumes = (
        db.query(Resume)
        .filter(Resume.owner_id == current_user.id, Resume.id.in_(resume_ids))
        .all()
    )
    if {resume.id for resume in resumes} != set(resume_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resume not found")

    for resume in resumes:
        delete_resume_record(resume, db)
    db.commit()
    return ResumeBulkDeleteResponse(deleted_ids=resume_ids)


@app.post("/api/resumes/{resume_id}/reprocess", response_model=ResumeRead)
def reprocess_resume(
    resume_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ResumeRead:
    resume = db.get(Resume, resume_id)
    if resume is None or resume.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resume not found")
    if not Path(resume.stored_path).exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found")

    resume.status = "processing"
    resume.error_message = None
    db.commit()

    try:
        extract_and_index_resume(resume)
        db.commit()
    except Exception as exc:
        delete_resume_vectors(resume.id)
        resume.status = "failed"
        resume.error_message = str(exc)
        db.commit()

    db.refresh(resume)
    return resume_to_read(resume)


@app.get("/api/resumes/{resume_id}/file")
def get_resume_file(
    resume_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    resume = db.get(Resume, resume_id)
    if resume is None or resume.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resume not found")
    path = Path(resume.stored_path)
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found")
    return FileResponse(path, filename=resume.original_filename, media_type=resume.content_type)


@app.delete("/api/resumes/{resume_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_resume(
    resume_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    resume = db.get(Resume, resume_id)
    if resume is None or resume.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resume not found")
    delete_resume_record(resume, db)
    db.commit()


@app.post("/api/search", response_model=SearchResponse)
def search(
    payload: SearchRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> SearchResponse:
    try:
        hits = search_vectors(payload.query, fetch_k=max(payload.top_k * 6, 24))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    results = [
        result
        for hit in hits
        if (result := hit_to_result(hit, payload.query, db)) is not None and result.score >= payload.min_score
    ][: payload.top_k]

    session = SearchSession(
        owner_id=current_user.id,
        query=payload.query,
        top_k=payload.top_k,
        result_ids_json=json_dumps([result.resume_id for result in results]),
        results_json=json_dumps([result.model_dump() for result in results]),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return SearchResponse(search_session_id=session.id, query=payload.query, results=results)


@app.post("/api/chat/sessions", response_model=ChatSessionRead)
def create_chat_session(
    payload: ChatSessionCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ChatSession:
    if payload.search_session_id is not None:
        search_session = db.get(SearchSession, payload.search_session_id)
        if search_session is None or search_session.owner_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Search session not found")
    session = ChatSession(
        owner_id=current_user.id,
        search_session_id=payload.search_session_id,
        title=payload.title or "Resume search chat",
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


@app.post("/api/chat/sessions/{session_id}/messages", response_model=ChatResponse)
def add_chat_message(
    session_id: int,
    payload: ChatMessageCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ChatResponse:
    session = db.get(ChatSession, session_id)
    if session is None or session.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found")

    context: list[dict] = []
    if session.search_session_id:
        search_session = db.get(SearchSession, session.search_session_id)
        if search_session is not None and search_session.owner_id == current_user.id:
            context = json_loads(search_session.results_json, [])
    if not context:
        try:
            hits = search_vectors(payload.message, fetch_k=12)
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        context = [
            result.model_dump()
            for hit in hits
            if (result := hit_to_result(hit, payload.message, db)) is not None
        ][:5]

    citations = citations_from_results(context)
    chat_context = enrich_context_with_resume_profiles(context, db)
    try:
        answer = generate_chat_answer(payload.message, chat_context)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"OpenAI chat request failed: {exc}") from exc

    user_message = ChatMessage(session_id=session.id, role="user", content=payload.message, citations_json="[]")
    assistant_message = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=answer,
        citations_json=json_dumps([citation.model_dump() for citation in citations]),
    )
    db.add_all([user_message, assistant_message])
    db.commit()
    db.refresh(user_message)
    db.refresh(assistant_message)

    return ChatResponse(
        user_message=ChatMessageRead(
            id=user_message.id,
            role=user_message.role,
            content=user_message.content,
            citations=[],
            created_at=user_message.created_at,
        ),
        assistant_message=ChatMessageRead(
            id=assistant_message.id,
            role=assistant_message.role,
            content=assistant_message.content,
            citations=citations,
            created_at=assistant_message.created_at,
        ),
    )
