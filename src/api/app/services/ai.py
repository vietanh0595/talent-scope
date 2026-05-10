from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI

from ..config import get_settings


MAX_CONTEXT_CANDIDATES = 6
MAX_CONTEXT_LIST_ITEMS = 6
MAX_CONTEXT_SNIPPETS = 3

PROFILE_CONTEXT_FIELDS = (
    ("overview", "Overview"),
    ("target_roles", "Target roles"),
    ("core_skills", "Core skills"),
    ("domain_experience", "Domain experience"),
    ("notable_projects", "Notable projects"),
    ("seniority_signals", "Seniority signals"),
    ("potential_gaps", "Potential gaps"),
)

CHAT_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You are helping a recruiter answer questions about retrieved resumes. "
            "Use only the provided resume context. Mention candidate names so citations can be attached by the app.\n\n"
            "Context rules:\n"
            "- AI profile context is a cached summary of the full resume.\n"
            "- Retrieved evidence snippets are raw resume chunks and are stronger grounding than summary text.\n"
            "- If the summary and snippets conflict, prefer the retrieved evidence snippets.\n"
            "- If evidence is missing, say that clearly.\n\n"
            "Formatting rules:\n"
            "- Keep the answer under 140 words unless the recruiter explicitly asks for detail.\n"
            "- Use Markdown formatting only for bold and simple bullets.\n"
            "- Emoji are allowed, but use at most 1-2 simple ones in the whole answer.\n"
            "- Start with '**Answer:**' and one short sentence.\n"
            "- Then use these headings when relevant: '**Evidence**', '**Gaps**', '**Recommendation**'.\n"
            "- Each bullet must be one short sentence.\n"
            "- Bold only key candidate names, skills, and final verdict words.\n"
            "- Do not paste long resume excerpts; summarize evidence.",
        ),
        (
            "human",
            "Question: {question}\n\nResume context:\n{resume_context}",
        ),
    ]
)


def _clean_string(value) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split()).strip()
    return cleaned or None


def _clean_string_list(value, limit: int = MAX_CONTEXT_LIST_ITEMS) -> list[str]:
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        normalized = _clean_string(item)
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    return cleaned


def _format_list_line(label: str, values: list[str]) -> str | None:
    if not values:
        return None
    return f"- {label}: {', '.join(values)}"


def format_chat_context(context: list[dict]) -> str:
    sections: list[str] = []
    for item in context[:MAX_CONTEXT_CANDIDATES]:
        candidate_name = _clean_string(item.get("candidate_name")) or "Unknown candidate"
        file_url = _clean_string(item.get("file_url")) or "Unknown file"
        lines = [f"Candidate: {candidate_name}", f"File: {file_url}"]

        role = _clean_string(item.get("role"))
        language = _clean_string(item.get("language"))
        years_experience = _clean_string(item.get("years_experience"))
        education = _clean_string(item.get("education"))
        metadata_lines = [
            f"- Role: {role}" if role else None,
            f"- Language: {language}" if language else None,
            f"- Years experience: {years_experience}" if years_experience else None,
            f"- Education: {education}" if education else None,
            _format_list_line("Extracted skills", _clean_string_list(item.get("skills"))),
        ]
        metadata = [line for line in metadata_lines if line]
        if metadata:
            lines.append("Structured resume metadata:")
            lines.extend(metadata)

        profile_context = item.get("profile_context") if isinstance(item.get("profile_context"), dict) else {}
        profile_lines: list[str] = []
        for field, label in PROFILE_CONTEXT_FIELDS:
            if field == "overview":
                overview = _clean_string(profile_context.get(field))
                if overview:
                    profile_lines.append(f"- {label}: {overview}")
                continue
            line = _format_list_line(label, _clean_string_list(profile_context.get(field)))
            if line:
                profile_lines.append(line)
        if profile_lines:
            lines.append("AI profile context summary:")
            lines.extend(profile_lines)

        snippets = _clean_string_list(item.get("snippets"), limit=MAX_CONTEXT_SNIPPETS)
        if snippets:
            lines.append("Retrieved evidence snippets:")
            lines.extend(f"- {snippet}" for snippet in snippets)
        else:
            lines.append("Retrieved evidence snippets: None provided.")

        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def build_chat_answer_chain(model: ChatOpenAI):
    input_mapping = RunnableLambda(
        lambda payload: {
            "question": payload["question"],
            "resume_context": format_chat_context(payload["context"]),
        }
    )
    return input_mapping | CHAT_PROMPT | model | StrOutputParser()


def generate_chat_answer(question: str, context: list[dict]) -> str:
    settings = get_settings()
    if not context:
        return "I do not have any resume evidence in scope yet. Run a search first, then ask a follow-up question."

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for resume chat.")

    llm = ChatOpenAI(model=settings.openai_chat_model, openai_api_key=settings.openai_api_key)
    chain = build_chat_answer_chain(llm)
    return chain.invoke({"question": question, "context": context})
