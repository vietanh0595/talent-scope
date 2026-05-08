from functools import lru_cache

from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..config import get_settings


PROFILE_TEXT_LIMIT = 30_000

PROFILE_EXTRACTION_SYSTEM_PROMPT = """
You extract structured candidate profile data from raw resume text.

Return only information supported by the resume text. Do not infer or invent missing fields.

Rules:
- candidate_name must be a real person name.
- Do not use section headings as names, such as "English - Intermediate", "Skills", "Education", or "Work Experience".
- Do not use company names, job board headers, website names, or document titles as candidate names.
- Preserve Vietnamese names and accents when extractable.
- If the extracted text has broken spacing in a name, repair only obvious spacing artifacts.
- candidate_email and candidate_phone must come directly from the resume.
- language must be one of: en, vi, es, hi, unknown.
- skills should be concise normalized skills, not long phrases.
- years_experience should be a short phrase, such as "5 years", or null if not supported.
- education should be the best concise education line, or null if not supported.
- recent_roles should contain likely job titles only, up to 4 items.
- summary should be 2-3 short recruiter-readable sentences.
- Use null for unknown scalar fields and [] for unknown list fields.
"""


class ExtractedProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_name: str | None = Field(description="Full candidate person name only, or null if not present.")
    candidate_email: str | None = Field(description="Email address found directly in the resume, or null.")
    candidate_phone: str | None = Field(description="Phone number found directly in the resume, or null.")
    language: str = Field(description="Primary resume language code: en, vi, es, hi, or unknown.")
    skills: list[str] = Field(description="Concise normalized skills supported by the resume.")
    years_experience: str | None = Field(description="Short years-of-experience phrase, or null.")
    education: str | None = Field(description="Best concise education line, or null.")
    recent_roles: list[str] = Field(description="Recent or likely job titles, up to 4.")
    summary: str | None = Field(description="2-3 sentence recruiter-readable profile summary, or null.")

    @field_validator(
        "candidate_name",
        "candidate_email",
        "candidate_phone",
        "language",
        "years_experience",
        "education",
        "summary",
        mode="before",
    )
    @classmethod
    def clean_scalar(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        cleaned = " ".join(value.split()).strip()
        return cleaned or None

    @field_validator("language")
    @classmethod
    def normalize_language(cls, value: str | None) -> str:
        normalized = (value or "unknown").lower().strip()
        return normalized if normalized in {"en", "vi", "es", "hi", "unknown"} else "unknown"

    @field_validator("skills", "recent_roles", mode="before")
    @classmethod
    def clean_list(cls, value):
        if value is None:
            return []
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

    @model_validator(mode="after")
    def limit_list_lengths(self):
        self.skills = self.skills[:20]
        self.recent_roles = self.recent_roles[:4]
        return self


@lru_cache
def get_openai_client() -> OpenAI:
    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for AI resume profile extraction.")
    return OpenAI(api_key=settings.openai_api_key)


def extract_profile_with_ai(text: str) -> ExtractedProfile:
    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for AI resume profile extraction.")

    response = get_openai_client().responses.parse(
        model=settings.openai_chat_model,
        input=[
            {"role": "system", "content": PROFILE_EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": text[:PROFILE_TEXT_LIMIT]},
        ],
        text_format=ExtractedProfile,
    )

    profile = response.output_parsed
    if profile is None:
        raise ValueError("AI profile extraction did not return structured data.")
    if not profile.candidate_name:
        raise ValueError("AI profile extraction did not return a candidate name.")
    return profile
