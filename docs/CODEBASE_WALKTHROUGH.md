# TalentScope Codebase Walkthrough

This document explains how the app works under the hood, following the same business flow a recruiter uses in the UI.

## 1. Codebase Shape

```text
CV-scanning-ai/
  README.md
  index.html                  # Original static prototype
  docs/
    CODEBASE_WALKTHROUGH.md   # This document
  src/
    api/                      # FastAPI backend
      app/
        main.py               # API routes and orchestration
        auth.py               # Password hashing and bearer token auth
        config.py             # Environment settings
        db.py                 # SQLAlchemy engine/session setup
        models.py             # SQLite ORM tables
        schemas.py            # Pydantic API request/response types
        services/
          resume_parser.py    # PDF/DOCX raw text extraction
          profile_extractor.py # OpenAI structured profile extraction
          vector_store.py     # ChromaDB and OpenAI embedding logic
          ai.py               # OpenAI chat answer generation
      data/
        uploads/              # Original uploaded resumes
        chroma/               # Persistent ChromaDB vector store
    web/                      # Angular frontend
      src/app/
        app.component.ts      # UI state and API calls
        app.component.html    # Screens and data binding
        app.component.css     # Recruiter dashboard styling
        app.config.ts         # Angular providers
```

The frontend owns the recruiter experience. The backend owns authentication, file storage, parsing, indexing, search, and AI answer generation.

## 2. Runtime Overview

```mermaid
flowchart LR
    Browser["Recruiter browser"] --> Angular["Angular app on :4200"]
    Angular --> FastAPI["FastAPI backend on :8000"]
    FastAPI --> SQLite["SQLite metadata DB"]
    FastAPI --> Uploads["Original files in data/uploads"]
    FastAPI --> Parser["Resume parser"]
    FastAPI --> Extractor["AI profile extractor"]
    FastAPI --> VectorSvc["Vector service"]
    Extractor --> OpenAIExtract["OpenAI Structured Outputs"]
    VectorSvc --> OpenAIEmb["OpenAI embeddings"]
    VectorSvc --> Chroma["ChromaDB in data/chroma"]
    FastAPI --> AISvc["AI chat service"]
    AISvc --> OpenAIChat["OpenAI chat model"]
```

The Angular app calls `http://localhost:8000/api/...`. Authenticated calls include a bearer token in the `Authorization` header. The backend validates the token, loads the current user, then handles the requested workflow.

## 3. App Startup

### Backend

The backend starts from:

```powershell
cd src/api
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Startup path:

1. `app.main` imports settings from `config.py`.
2. `FastAPI(...)` creates the API app.
3. CORS is configured for the Angular dev server.
4. On startup, `init_db()` from `db.py` runs.
5. `init_db()` creates required folders and SQLite tables.

Key code:

- `config.py`: reads `.env`, including `OPENAI_API_KEY`, model names, upload folder, Chroma folder, and CORS origins.
- `db.py`: builds the SQLAlchemy engine and `SessionLocal`.
- `models.py`: defines the tables that `Base.metadata.create_all()` creates.
- `main.py`: registers routes and request handlers.

### Frontend

The frontend starts from:

```powershell
cd src/web
npm start
```

Startup path:

1. Angular bootstraps `AppComponent`.
2. `app.config.ts` provides `HttpClient`.
3. `app.component.ts` checks `localStorage` for a saved `talentscope_token`.
4. If a token exists, the UI calls `/api/me` and then `/api/resumes`.
5. If no token exists, the login/register screen is shown.

## 4. Business Flow 1: Recruiter Signs In

```mermaid
sequenceDiagram
    participant UI as app.component.ts
    participant API as main.py
    participant Auth as auth.py
    participant DB as SQLite

    UI->>API: POST /api/auth/login or /api/auth/register
    API->>DB: Find or create User
    API->>Auth: verify_password or hash_password
    API->>Auth: create_access_token(user)
    API-->>UI: AuthResponse with token and user
    UI->>UI: Save token in localStorage
```

Frontend method:

- `authenticate()` in `app.component.ts`

Backend handlers:

- `register()` in `main.py`
- `login()` in `main.py`

Under the hood:

- Registration lowercases the email, checks if it exists, hashes the password, saves the user, then returns a token.
- Login loads the user by email and verifies the password hash.
- `auth.py` creates a simple HMAC-signed token with `sub`, `email`, and `exp`.
- Later requests call `get_current_user()`, which validates the token and loads the user from SQLite.

Why this matters to the business flow:

- Every resume belongs to a user.
- Search sessions and chat sessions are also tied to the authenticated recruiter.
- The backend prevents one user from opening another user's resume files.

## 5. Business Flow 2: Recruiter Uploads Resumes

```mermaid
flowchart TD
    A["User selects PDF/DOCX files"] --> B["Angular builds FormData"]
    B --> C["POST /api/resumes"]
    C --> D["Create Resume row with status processing"]
    D --> E["Save original file to data/uploads"]
    E --> F["Parse PDF/DOCX text"]
    F --> G["Extract profile metadata with OpenAI"]
    G --> H["Save metadata in SQLite"]
    H --> I["Section-aware chunk resume text"]
    I --> J["Create OpenAI embeddings"]
    J --> K["Store chunks in ChromaDB"]
    K --> L["Mark Resume indexed"]
```

Frontend methods:

- `onFilesSelected()`
- `uploadSelectedFiles()`
- `loadResumes()`

Backend handler:

- `upload_resume()` in `main.py`

Service calls:

- `parse_resume_text()` in `resume_parser.py`
- `extract_profile_with_ai()` in `profile_extractor.py`
- `index_resume()` in `vector_store.py`

Under the hood:

1. Angular reads selected files from the file input.
2. For each file, Angular sends `POST /api/resumes` with `multipart/form-data`.
3. FastAPI validates that the file extension is `.pdf` or `.docx`.
4. A `Resume` row is created with `status="processing"`.
5. The original file is saved to `src/api/data/uploads`.
6. `parse_resume_text()` extracts and normalizes raw text.
7. `extract_profile_with_ai()` sends that text to OpenAI Structured Outputs and receives profile metadata:
   - language
   - candidate name
   - email
   - phone
   - skills
   - years of experience
   - education
   - recent roles
   - summary
8. The backend stores the extracted profile in SQLite.
9. `index_resume()` chunks the resume text. It first looks for common English and Vietnamese section headings, then falls back to the existing size-based chunking behavior for long sections or resumes with no detected headings.
10. `OpenAIEmbeddings` embeds each chunk.
11. ChromaDB stores the chunk vectors and metadata.
12. The resume is marked `indexed`.

Failure behavior:

- If the file has too little extractable text, it is marked `failed`.
- If OpenAI embedding fails, it is marked `failed`.
- If the file is too large, the backend rejects it and removes the partial file.

The important design choice:

- Original files and vector data are both retained.
- SQLite stores the canonical resume record.
- Chroma stores searchable chunks that point back to the SQLite resume ID and original file path.

## 6. Business Flow 3: Resume Parsing And AI Extraction

```mermaid
flowchart LR
    File["PDF/DOCX file"] --> Extract["extract_text"]
    Extract --> Normalize["normalize_text"]
    Normalize --> Parsed["ParsedResumeText"]
    Normalize --> AI["OpenAI Structured Outputs"]
    AI --> Profile["ExtractedProfile"]
    Parsed --> Chunks["Section-aware Chroma chunking"]
    Profile --> DB["SQLite metadata"]
```

Core files:

- `src/api/app/services/resume_parser.py`
- `src/api/app/services/profile_extractor.py`

How it works:

- PDFs are read with `pypdf.PdfReader`.
- DOCX files are read with `python-docx`.
- Text is normalized to remove excessive spacing and blank lines.
- Profile fields are extracted by OpenAI into a Pydantic `ExtractedProfile` schema.
- Resume text is chunked by `vector_store.py`. The chunker detects short standalone section headings such as `Skills`, `Experience`, `Kỹ năng`, and `Kinh nghiệm`; adds the heading to each chunk; and splits oversized sections with the configured overlap.
- If AI extraction fails or no candidate name is returned, the resume is marked `failed`.

There is no heuristic fallback for metadata. Local parsing only extracts raw resume text.

## 7. Business Flow 4: Recruiter Searches With A JD Or Skills Prompt

```mermaid
sequenceDiagram
    participant UI as Angular Search UI
    participant API as main.py
    participant Vector as vector_store.py
    participant OpenAI as OpenAI Embeddings
    participant Chroma as ChromaDB
    participant DB as SQLite

    UI->>API: POST /api/search
    API->>Vector: search_vectors(query)
    Vector->>OpenAI: Embed query
    Vector->>Chroma: similarity_search_with_score
    Chroma-->>Vector: Matching resume chunks
    Vector-->>API: SearchHit grouped by resume_id
    API->>DB: Load Resume records
    API->>API: Convert hits to SearchResult
    API->>DB: Save SearchSession snapshot
    API-->>UI: SearchResponse
```

Frontend method:

- `runSearch()` in `app.component.ts`

Backend handler:

- `search()` in `main.py`

Service call:

- `search_vectors()` in `vector_store.py`

Under the hood:

1. Angular sends the query, `top_k`, and `min_score`.
2. The backend embeds the query with OpenAI.
3. ChromaDB returns matching chunks and similarity distances.
4. `search_vectors()` groups chunks by `resume_id`.
5. For each resume, the service keeps the best score and up to three snippets.
6. `main.py` loads the matching `Resume` rows from SQLite.
7. `hit_to_result()` builds UI-friendly results:
   - candidate name
   - role
   - language
   - score
   - skills
   - education
   - source snippets
   - match reasons
   - file URL
8. The backend saves a `SearchSession` with a snapshot of results.
9. Angular displays ranked candidates and opens the first result in the detail drawer.

Why the result snapshot exists:

- Chat uses the current search result set.
- Saving the snapshot makes chat stable even if the resume library changes later.

## 8. Business Flow 5: Recruiter Reviews A Candidate

```mermaid
flowchart TD
    A["User clicks candidate row"] --> B["Angular sets selectedResult"]
    B --> C["Detail drawer opens"]
    C --> D["Show score, skills, education, snippets"]
    C --> E["Open original resume file"]
    E --> F["GET /api/resumes/{id}/file"]
```

Frontend behavior:

- Candidate rows are rendered from `results()`.
- Clicking a candidate calls `selectResult(result)`.
- The drawer reads from `selectedResult()`.
- Clicking "Open original resume file" calls `openResumeFile(file_url)`.

Backend file handler:

- `get_resume_file()` in `main.py`

Under the hood:

1. Angular requests the file as a blob.
2. The backend verifies the authenticated user owns the resume.
3. The backend checks that `stored_path` exists.
4. FastAPI returns a `FileResponse`.
5. Angular opens the blob in a new browser tab.

This is why Chroma metadata and SQLite metadata both preserve the original file reference.

## 9. Business Flow 6: Recruiter Manages The Resume Library

```mermaid
flowchart TD
    A["User opens Resume library"] --> B["Angular renders resumes from /api/resumes"]
    B --> C["User selects one or more rows"]
    C --> D{"Delete action"}
    D --> E["Single delete: DELETE /api/resumes/{id}"]
    D --> F["Bulk delete: POST /api/resumes/bulk-delete"]
    E --> G["delete_resume_record"]
    F --> H["Validate all selected resumes belong to user"]
    H --> G
    G --> I["Delete vectors, stored files, and SQLite rows"]
    I --> J["Angular removes deleted rows and clears selection"]
```

Frontend methods:

- `toggleResumeSelection()` and `toggleAllResumeSelection()` in `app.component.ts`
- `deleteResume()` in `app.component.ts`
- `deleteSelectedResumes()` in `app.component.ts`
- `removeDeletedResumes()` in `app.component.ts`

Backend handlers and schemas:

- `delete_resume()` handles `DELETE /api/resumes/{resume_id}`.
- `bulk_delete_resumes()` handles `POST /api/resumes/bulk-delete`.
- `delete_resume_record()` is the shared cleanup helper.
- `ResumeBulkDeleteRequest` accepts `resume_ids`.
- `ResumeBulkDeleteResponse` returns `deleted_ids`.

Under the hood:

1. The Resume library view uses `selectedResumeIds` to track checked rows.
2. The select-all checkbox selects or clears every loaded resume row and uses an indeterminate state for partial selection.
3. Browser confirmation runs before single or bulk delete.
4. Single delete calls the existing `DELETE /api/resumes/{id}` endpoint.
5. Bulk delete sends all selected IDs to `/api/resumes/bulk-delete`.
6. Bulk delete is all-or-nothing: if any requested resume is missing or belongs to another user, the backend returns `404` and deletes none.
7. Successful deletes remove Chroma vectors, stored original files, and SQLite rows through the same helper.
8. Angular removes deleted resumes from `resumes`, clears deleted IDs from `selectedResumeIds`, and removes deleted candidates from current search results.

## 10. Business Flow 7: Recruiter Chats Over Current Results

```mermaid
sequenceDiagram
    participant UI as Angular Chat UI
    participant API as main.py
    participant DB as SQLite
    participant AI as ai.py
    participant OpenAI as OpenAI Chat

    UI->>API: POST /api/chat/sessions
    API->>DB: Create ChatSession linked to SearchSession
    API-->>UI: chat_session_id
    UI->>API: POST /api/chat/sessions/{id}/messages
    API->>DB: Load SearchSession results_json
    API->>AI: generate_chat_answer(question, context)
    AI->>OpenAI: Ask using only resume evidence
    OpenAI-->>AI: Answer
    API->>DB: Store user and assistant messages
    API-->>UI: Assistant answer with citations
```

Frontend method:

- `sendChat()` in `app.component.ts`

Backend handlers:

- `create_chat_session()` in `main.py`
- `add_chat_message()` in `main.py`

AI service:

- `generate_chat_answer()` in `services/ai.py`

Under the hood:

1. After search, Angular remembers `latestSearchSessionId`.
2. The first chat message creates a `ChatSession` linked to that search session.
3. Each chat question is sent to `/api/chat/sessions/{id}/messages`.
4. The backend loads the stored search result snapshot.
5. The backend sends the recruiter question and resume evidence to OpenAI.
6. The answer is stored as a `ChatMessage`.
7. Citations are derived from the top resume results and returned to the frontend.
8. Angular renders the answer and citation buttons.

If a chat session has no linked search:

- The backend searches vectors using the chat message as the query.
- It then answers from that newly retrieved context.

## 11. Backend Call Graph

```mermaid
flowchart TD
    Main["main.py route handlers"]
    Auth["auth.py"]
    DB["db.py / models.py"]
    Schemas["schemas.py"]
    Parser["resume_parser.py"]
    Extractor["profile_extractor.py"]
    Vector["vector_store.py"]
    AI["ai.py"]

    Main --> Auth
    Main --> DB
    Main --> Schemas
    Main --> Parser
    Main --> Extractor
    Main --> Vector
    Main --> AI
    Parser --> PDF["pypdf"]
    Parser --> DOCX["python-docx"]
    Vector --> OpenAIEmb["OpenAIEmbeddings"]
    Vector --> Chroma["Chroma"]
    AI --> ChatOpenAI["ChatOpenAI"]
```

`main.py` is the orchestration layer. It should stay thin over time. As features grow, heavy logic should move into service modules rather than being added directly to route handlers.

## 12. Frontend State Model

`app.component.ts` uses Angular signals for app state:

| Signal or field | Purpose |
| --- | --- |
| `token` | Current bearer token from local storage |
| `user` | Authenticated user profile |
| `activeView` | Current screen: search, uploads, resumes, chats |
| `resumes` | Resume library loaded from `/api/resumes` |
| `selectedResumeIds` | Checked resume IDs in the Resume library |
| `results` | Latest ranked search results |
| `selectedResult` | Candidate shown in the detail drawer |
| `messages` | Current chat messages |
| `busy` | Shared loading state for search/chat/auth |
| `uploadBusy` | Upload-specific loading state |
| `deleteBusy` | Resume delete loading state |
| `latestSearchSessionId` | Search session used to scope chat |
| `chatSessionId` | Current backend chat session |

Frontend request pattern:

```mermaid
flowchart LR
    UserAction["User action"] --> Method["Component method"]
    Method --> Http["HttpClient request"]
    Http --> API["FastAPI endpoint"]
    API --> Response["Typed response"]
    Response --> Signal["Update Angular signal"]
    Signal --> Template["Template rerenders"]
```

Examples:

- Upload button calls `uploadSelectedFiles()`, then refreshes `resumes`.
- Search button calls `runSearch()`, then updates `results`, `selectedResult`, and `messages`.
- Chat form calls `sendChat()`, then appends the assistant message.
- Resume delete buttons call `deleteResume()` or `deleteSelectedResumes()`, then remove deleted rows from local signals.

## 13. Data Ownership And Persistence

```mermaid
flowchart TD
    User["User"] --> Resume["Resume rows in SQLite"]
    Resume --> File["Original file in data/uploads"]
    Resume --> Chunk["Vector chunks in ChromaDB"]
    User --> Search["SearchSession rows"]
    Search --> Snapshot["results_json snapshot"]
    User --> Chat["ChatSession rows"]
    Chat --> Message["ChatMessage rows"]
```

SQLite is the source of truth for app entities. ChromaDB is the search index. Filesystem storage is the source of truth for the original uploaded document.

When deleting resumes:

1. The backend validates ownership for the single resume or the full bulk-delete ID set.
2. Bulk delete returns `404` before any cleanup if one requested ID is missing or owned by another user.
3. It deletes Chroma vectors for each `resume_id`.
4. It deletes the stored file.
5. It deletes the SQLite resume row.

## 14. Important Implementation Details

### OpenAI Is Required

The backend requires:

```env
OPENAI_API_KEY=...
OPENAI_CHAT_MODEL=gpt-5-mini
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
```

If `OPENAI_API_KEY` is missing:

- `/api/health` reports `openai_configured: false`.
- Upload/indexing fails when embeddings are needed.
- Chat fails when answer generation is needed.

### Chroma Metadata

Each vector chunk stores metadata similar to:

```json
{
  "resume_id": "12",
  "chunk_index": "0",
  "section": "skills",
  "section_title": "Kỹ năng",
  "candidate_name": "Jane Nguyen",
  "language": "vi",
  "original_filename": "jane-nguyen.pdf",
  "stored_path": "data/uploads/12-jane-nguyen.pdf",
  "skills": "Python, FastAPI, Angular"
}
```

This lets the vector search result reconnect to the resume record and original file.

### Section-Aware Chunking

`vector_store.py` keeps the public `chunk_text(text) -> list[str]` API, but internally uses `chunk_resume_text()` so indexing can also store section metadata. The flow is:

1. Normalize each candidate heading with lowercase, punctuation cleanup, accent removal, and Vietnamese `đ` to `d`.
2. Match only short standalone lines against a conservative English/Vietnamese heading alias map.
3. Split the resume into sections when headings are found.
4. Prefix chunk content with the detected heading, for example `[Skills]` or `[Kỹ năng]`.
5. Split oversized sections with the existing `chunk_size` and `chunk_overlap` settings.
6. If no headings are detected, use the original size-based chunking behavior.

This improves retrieval context without adding an LLM call, a database migration, or a new reindex endpoint.

### Search Scoring

Chroma returns distances. `search_vectors()` converts distance into a simple 0-100 score:

```python
score = max(0, min(100, round(100 / (1 + float(distance)))))
```

This is an MVP-friendly display score, not a calibrated hiring score.

### Chat Context

Chat does not search the entire database by default. It uses the latest `SearchSession.results_json` so follow-up answers are scoped to what the recruiter is reviewing.

## 15. Where To Extend Next

Practical next backend improvements:

- Move upload parsing/indexing into a background worker.
- Add LLM-based structured profile extraction.
- Add normalized skills and aliases.
- Add cross-language query expansion before vector search.
- Add saved chat history listing in the frontend.
- Add admin controls for file retention and delete policies.
- Add Postgres migration when moving beyond local MVP scale.

Practical next frontend improvements:

- Add upload progress per file.
- Add filters for language, skills, upload date, and status.
- Add candidate comparison view.
- Add saved search sessions.
- Add richer error states for failed extraction and missing OpenAI configuration.
