from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class AuthRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)


class UserRead(BaseModel):
    id: int
    email: EmailStr
    created_at: datetime

    model_config = {"from_attributes": True}


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserRead


class ResumeRead(BaseModel):
    id: int
    original_filename: str
    status: str
    error_message: str | None = None
    language: str | None = None
    candidate_name: str | None = None
    candidate_email: str | None = None
    candidate_phone: str | None = None
    skills: list[str] = []
    years_experience: str | None = None
    education: str | None = None
    recent_roles: list[str] = []
    summary: str | None = None
    file_url: str
    created_at: datetime


class ResumeBulkDeleteRequest(BaseModel):
    resume_ids: list[int] = Field(min_length=1)


class ResumeBulkDeleteResponse(BaseModel):
    deleted_ids: list[int]


class SearchRequest(BaseModel):
    query: str = Field(min_length=3)
    top_k: int = Field(default=5, ge=1, le=20)
    min_score: int = Field(default=0, ge=0, le=100)


class SearchResult(BaseModel):
    resume_id: int
    candidate_name: str
    role: str
    language: str | None
    score: int
    skills: list[str]
    years_experience: str | None
    education: str | None
    file_name: str
    file_url: str
    snippets: list[str]
    match_reasons: list[str]


class SearchResponse(BaseModel):
    search_session_id: int
    query: str
    results: list[SearchResult]


class ChatSessionCreate(BaseModel):
    search_session_id: int | None = None
    title: str | None = None


class ChatSessionRead(BaseModel):
    id: int
    search_session_id: int | None
    title: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ChatMessageCreate(BaseModel):
    message: str = Field(min_length=1)


class Citation(BaseModel):
    resume_id: int
    candidate_name: str
    file_url: str


class ChatMessageRead(BaseModel):
    id: int | None = None
    role: str
    content: str
    citations: list[Citation] = []
    created_at: datetime | None = None


class ChatResponse(BaseModel):
    user_message: ChatMessageRead
    assistant_message: ChatMessageRead
