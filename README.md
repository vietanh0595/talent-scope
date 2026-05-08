# TalentScope Resume Search

TalentScope is a recruiter-facing AI resume search MVP. Recruiters upload resumes, the backend extracts profile data, stores the original files, vectorizes resume chunks with OpenAI embeddings, indexes them in ChromaDB, and lets recruiters search or chat over the resume collection using job requirements, skills, or a full JD.

## Business Flow

The app is designed around a recruiter workflow:

1. Recruiter signs in.
2. Recruiter uploads text-based PDF/DOCX resumes.
3. Backend stores each original file, extracts raw text, and uses OpenAI Structured Outputs for profile metadata.
4. Backend chunks the resume text by English/Vietnamese resume sections when possible, then stores OpenAI embeddings in ChromaDB.
5. Recruiter enters a job prompt, skills list, or JD.
6. Backend embeds the query, searches ChromaDB, groups chunk matches by resume, and returns ranked candidates.
7. Recruiter reviews match reasons, resume snippets, skills, and the original source file.
8. Recruiter asks follow-up questions over the latest ranked result set.
9. Backend answers with OpenAI chat using only retrieved resume context and returns citations.

```mermaid
flowchart TD
    A["Recruiter signs in"] --> B["Upload PDF/DOCX resumes"]
    B --> C["Extract resume text and profile metadata"]
    C --> D["Store original file on disk"]
    C --> E["Section-aware chunking and embeddings"]
    E --> F["Store vectors in ChromaDB with file metadata"]
    G["Recruiter enters JD or skills prompt"] --> H["Embed query and search ChromaDB"]
    H --> I["Return ranked resume matches"]
    I --> J["Recruiter reviews snippets and original file"]
    I --> K["Recruiter asks chat follow-up"]
    K --> L["OpenAI answers from retrieved resume context"]
```

## System Architecture

```mermaid
flowchart LR
    UI["Angular frontend"] --> API["FastAPI app"]
    API --> AUTH["Auth dependency"]
    API --> DB["SQLite metadata DB"]
    API --> FILES["Stored original resumes"]
    API --> PARSER["Resume parser service"]
    API --> EXTRACTOR["AI profile extractor"]
    API --> VECTOR["Vector store service"]
    API --> CHAT["AI chat service"]
    VECTOR --> CHROMA["Persistent ChromaDB"]
    VECTOR --> EMB["OpenAI embeddings"]
    EXTRACTOR --> LLM2["OpenAI structured outputs"]
    CHAT --> LLM["OpenAI chat model"]
```

Core storage responsibilities:

- SQLite stores users, resume records, extracted metadata, search sessions, chat sessions, and chat messages.
- `data/uploads` stores original resume files for recruiter review.
- ChromaDB stores vectorized resume chunks and metadata such as `resume_id`, `chunk_index`, `section`, `section_title`, `candidate_name`, `language`, `original_filename`, `stored_path`, and extracted skills.
- OpenAI is required for embeddings and chat. There is no local embedding fallback.

## Technical Structure

Backend code lives in `src/api/app`.

| File | Responsibility |
| --- | --- |
| `main.py` | FastAPI app, routes, request orchestration, response shaping |
| `config.py` | Environment settings and runtime paths |
| `db.py` | SQLAlchemy engine/session setup and database initialization |
| `models.py` | SQLite ORM models for users, resumes, searches, chats |
| `schemas.py` | Pydantic request/response contracts |
| `auth.py` | Password hashing, token creation, token parsing, current-user dependency |
| `services/resume_parser.py` | PDF/DOCX raw text extraction and normalization |
| `services/profile_extractor.py` | OpenAI Structured Outputs extraction for candidate profile metadata |
| `services/vector_store.py` | Chunking, OpenAI embedding setup, Chroma indexing/search |
| `services/ai.py` | OpenAI chat answer generation over retrieved resume evidence |

Frontend code lives in `src/web/src/app`.

| File | Responsibility |
| --- | --- |
| `app.component.ts` | Angular state, API calls, auth, upload, search, chat, file opening |
| `app.component.html` | Recruiter UI screens and data binding |
| `app.component.css` | Dashboard styling based on the approved prototype |
| `app.config.ts` | Angular app providers, including `HttpClient` |

## Backend Request Handling

### Authentication

Routes:

- `POST /api/auth/register`
- `POST /api/auth/login`
- `GET /api/me`

Flow:

```mermaid
sequenceDiagram
    participant UI as Angular UI
    participant API as FastAPI
    participant Auth as auth.py
    participant DB as SQLite

    UI->>API: POST /api/auth/login
    API->>DB: Load user by email
    API->>Auth: verify_password
    Auth-->>API: Valid or invalid
    API->>Auth: create_access_token
    API-->>UI: Bearer token and user profile
```

Passwords are hashed with PBKDF2-HMAC-SHA256 and a per-user salt. Tokens are HMAC-signed JSON payloads containing `sub`, `email`, and `exp`. Protected routes use `get_current_user`, which validates the `Authorization: Bearer <token>` header and loads the user from SQLite.

### Resume Upload And Indexing

Route:

- `POST /api/resumes`

Flow:

```mermaid
sequenceDiagram
    participant UI as Angular UI
    participant API as FastAPI main.py
    participant Parser as resume_parser.py
    participant Extractor as profile_extractor.py
    participant DB as SQLite
    participant Vector as vector_store.py
    participant OpenAI as OpenAI Embeddings
    participant Chroma as ChromaDB
    participant Files as data/uploads

    UI->>API: POST /api/resumes with PDF/DOCX
    API->>DB: Create Resume status processing
    API->>Files: Save original file
    API->>Parser: parse_resume_text(file_path)
    Parser-->>API: raw normalized text
    API->>Extractor: extract_profile_with_ai(text)
    Extractor-->>API: structured profile metadata
    API->>DB: Save AI profile metadata
    API->>Vector: index_resume(resume_id, text, metadata)
    Vector->>Vector: chunk_text with English/Vietnamese section detection
    Vector->>OpenAI: Embed resume chunks
    Vector->>Chroma: Store vectors and metadata
    API->>DB: Mark Resume indexed or failed
    API-->>UI: ResumeRead response
```

Important behavior:

- Only `.pdf` and `.docx` files are accepted.
- Original files are retained in `src/api/data/uploads`.
- Low-text files are marked failed because OCR is not part of v1.
- If `OPENAI_API_KEY` is missing or OpenAI indexing fails, the resume status becomes `failed`.
- Chroma metadata points back to the SQLite resume record and original file path.
- Resume chunks are prefixed with detected section labels such as `[Skills]` or `[Kỹ năng]`. If no headings are detected, the backend uses the original size-based chunking fallback.

### Resume Search

Route:

- `POST /api/search`

Flow:

```mermaid
sequenceDiagram
    participant UI as Angular UI
    participant API as FastAPI main.py
    participant Vector as vector_store.py
    participant OpenAI as OpenAI Embeddings
    participant Chroma as ChromaDB
    participant DB as SQLite

    UI->>API: POST /api/search with query, top_k, min_score
    API->>Vector: search_vectors(query)
    Vector->>OpenAI: Embed query
    Vector->>Chroma: Similarity search chunks
    Chroma-->>Vector: Matching chunks and distances
    Vector-->>API: Grouped SearchHit records by resume_id
    API->>DB: Load Resume metadata for each hit
    API->>DB: Store SearchSession with result snapshot
    API-->>UI: Ranked SearchResponse
```

The search layer retrieves matching chunks, groups them by `resume_id`, keeps the best score per resume, collects up to three evidence snippets, loads profile metadata from SQLite, and returns recruiter-friendly `SearchResult` objects.

### Chat Over Results

Routes:

- `POST /api/chat/sessions`
- `POST /api/chat/sessions/{session_id}/messages`

Flow:

```mermaid
sequenceDiagram
    participant UI as Angular UI
    participant API as FastAPI main.py
    participant DB as SQLite
    participant AI as ai.py
    participant OpenAI as OpenAI Chat

    UI->>API: POST /api/chat/sessions with search_session_id
    API->>DB: Create ChatSession linked to latest SearchSession
    API-->>UI: ChatSession id
    UI->>API: POST /messages with recruiter question
    API->>DB: Load SearchSession result snapshot
    API->>AI: generate_chat_answer(question, context)
    AI->>OpenAI: Prompt with retrieved resume evidence
    OpenAI-->>AI: Answer
    API->>DB: Store user and assistant messages
    API-->>UI: Answer plus candidate citations
```

By default, chat uses the latest search result set. If a chat session has no linked search results, the backend performs a vector search using the chat message as the query, then answers from those retrieved resumes.

### Original Resume Retrieval

Route:

- `GET /api/resumes/{resume_id}/file`

The backend verifies the authenticated user owns the resume, checks that the stored file exists, and returns a `FileResponse` using the original filename and content type.

## API Summary

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Check backend status, model names, and OpenAI configuration |
| `POST` | `/api/auth/register` | Create user and return bearer token |
| `POST` | `/api/auth/login` | Authenticate user and return bearer token |
| `GET` | `/api/me` | Return current authenticated user |
| `POST` | `/api/resumes` | Upload, parse, store, and index one resume |
| `GET` | `/api/resumes` | List current user's resumes |
| `GET` | `/api/resumes/{resume_id}` | Read one resume metadata record |
| `POST` | `/api/resumes/{resume_id}/reprocess` | Re-run AI profile extraction and refresh Chroma vectors |
| `GET` | `/api/resumes/{resume_id}/file` | Open/download original uploaded resume |
| `DELETE` | `/api/resumes/{resume_id}` | Delete SQLite record, vectors, and stored file |
| `POST` | `/api/search` | Semantic resume search from a JD/skills prompt |
| `POST` | `/api/chat/sessions` | Create chat session, optionally linked to a search |
| `POST` | `/api/chat/sessions/{session_id}/messages` | Ask follow-up question and receive cited answer |

## Data Model Summary

```mermaid
erDiagram
    User ||--o{ Resume : owns
    User ||--o{ SearchSession : creates
    User ||--o{ ChatSession : creates
    SearchSession ||--o{ ChatSession : scopes
    ChatSession ||--o{ ChatMessage : contains

    User {
        int id
        string email
        string password_hash
        string password_salt
    }

    Resume {
        int id
        int owner_id
        string original_filename
        string stored_path
        string status
        text extracted_text
        string candidate_name
        text skills_json
    }

    SearchSession {
        int id
        int owner_id
        text query
        text results_json
    }

    ChatSession {
        int id
        int owner_id
        int search_session_id
        string title
    }

    ChatMessage {
        int id
        int session_id
        string role
        text content
        text citations_json
    }
```

## Run Backend

```powershell
cd src/api
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `src/api/.env` and set:

```env
OPENAI_API_KEY=your-openai-api-key
OPENAI_CHAT_MODEL=gpt-5-mini
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
```

Then run:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
```

## Run Frontend

```powershell
cd src/web
npm install
npm start
```

Open `http://127.0.0.1:4200`.

## Current MVP Limitations

- No OCR for scanned/image-only resumes.
- No background worker yet; upload parsing/indexing happens during the upload request.
- Resume profile extraction uses OpenAI Structured Outputs and runs synchronously during upload/reprocess.
- Chat history listing is not fully implemented in the frontend yet.
- SQLite and local ChromaDB are intended for the internal MVP scale, not enterprise deployment.
