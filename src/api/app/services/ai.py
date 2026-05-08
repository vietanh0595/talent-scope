from langchain_openai import ChatOpenAI

from ..config import get_settings


def generate_chat_answer(question: str, context: list[dict]) -> str:
    settings = get_settings()
    if not context:
        return "I do not have any resume evidence in scope yet. Run a search first, then ask a follow-up question."

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for resume chat.")

    context_text = "\n\n".join(
        f"Candidate: {item['candidate_name']}\nFile: {item['file_url']}\nEvidence: {' | '.join(item['snippets'])}"
        for item in context[:6]
    )
    prompt = (
        "You are helping a recruiter answer questions about retrieved resumes. "
        "Use only the provided resume evidence. Mention candidate names so citations can be attached by the app.\n\n"
        "Formatting rules:\n"
        "- Keep the answer under 140 words unless the recruiter explicitly asks for detail.\n"
        "- Use Markdown formatting only for bold and simple bullets.\n"
        "- Emoji are allowed, but use at most 1-2 simple ones in the whole answer.\n"
        "- Start with '**Answer:**' and one short sentence.\n"
        "- Then use these headings when relevant: '**Evidence**', '**Gaps**', '**Recommendation**'.\n"
        "- Each bullet must be one short sentence.\n"
        "- Bold only key candidate names, skills, and final verdict words.\n"
        "- Do not paste long resume excerpts; summarize evidence.\n"
        "- If evidence is missing, say that clearly.\n\n"
        f"Question: {question}\n\nResume evidence:\n{context_text}"
    )
    llm = ChatOpenAI(model=settings.openai_chat_model, openai_api_key=settings.openai_api_key)
    response = llm.invoke(prompt)
    return str(response.content)
