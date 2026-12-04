# CodePath AI

**A Dependency-Aware Intelligent System for Codebase Understanding and Developer Onboarding**

CodePath AI helps developers quickly understand unfamiliar Python repositories by turning a public GitHub URL into structured insights about project layout, components, dependencies, and architecture.

---

## Phase 1 Objectives

Phase 1 establishes the backend foundation and public GitHub repository ingestion pipeline:

- Validate and normalize public HTTPS GitHub repository URLs.
- Retrieve repository metadata and default-branch source ZIP archives via the GitHub REST API (without cloning full Git history).
- Extract archives safely with Zip Slip, symlink, and size-limit protections.
- Recursively discover Python (`.py`) source files while excluding irrelevant caches, virtual environments, and build artifacts.
- Compute dynamic repository statistics and build a hierarchical directory structure.
- Persist a local JSON inventory manifest per ingestion workspace and expose REST endpoints to analyze and retrieve repositories.

---

## Project Directory Structure

```text
CodePath-AI/
│
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py
│   │   │
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   └── routes/
│   │   │       ├── __init__.py
│   │   │       └── repository.py
│   │   │
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   ├── github_service.py
│   │   │   └── inventory_service.py
│   │   │
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   └── repository.py
│   │   │
│   │   └── core/
│   │       ├── __init__.py
│   │       ├── config.py
│   │       ├── exceptions.py
│   │       └── logging.py
│   │
│   ├── tests/
│   │   ├── __init__.py
│   │   ├── conftest.py
│   │   ├── test_api.py
│   │   ├── test_file_discovery.py
│   │   ├── test_github_service.py
│   │   ├── test_security.py
│   │   └── test_url_validation.py
│   │
│   ├── requirements.txt
│   └── .env.example
│
├── storage/
│   └── repositories/
│
├── .gitignore
└── README.md
```

---

## Technology Stack (Phase 1)

- **Language:** Python 3.11+
- **Web Framework:** FastAPI
- **ASGI Server:** Uvicorn
- **Validation & Settings:** Pydantic v2 & Pydantic Settings
- **HTTP Client:** HTTPX
- **Static & Graph Analysis:** Python `ast` & NetworkX
- **Semantic Indexing & Vector Search:** Google GenAI (`gemini-embedding-001`) & MongoDB Atlas (`pymongo`)
- **Archive Processing:** Python Standard Library (`zipfile`)
- **Testing:** Pytest & FastAPI `TestClient`

---

## Installation & Setup

### 1. Navigate to the backend directory

```bash
cd CodePath-AI/backend
```

### 2. Create and activate a Python virtual environment

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Copy `.env.example` to `.env` inside `CodePath-AI/backend/` and adjust values as needed:

```bash
cp .env.example .env
```

Available settings:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `APP_NAME` | `"CodePath AI"` | Application display name |
| `APP_VERSION` | `"0.1.0"` | Application version |
| `DEBUG` | `false` | Enable debug mode |
| `LOG_LEVEL` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `GITHUB_TOKEN` | *(empty)* | Optional GitHub personal access token to increase API rate limits |
| `MAX_REPOSITORY_SIZE_MB` | `100` | Maximum allowed repository/archive download and extraction size in MB |
| `MAX_EXTRACTED_FILES` | `20000` | Maximum number of archive entries allowed during extraction |
| `REQUEST_TIMEOUT` | `30` | HTTP request timeout in seconds |
| `REPOSITORY_STORAGE_PATH` | `../storage/repositories` | Directory where extracted repositories and manifests are stored |
| `GEMINI_API_KEY` | *(empty)* | Google Gemini API key for embedding generation |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-001` | Gemini embedding model identifier |
| `EMBEDDING_DIMENSIONS` | `768` | Vector dimensionality (`1..3072`; must match the Atlas vector index) |
| `EMBEDDING_BATCH_SIZE` | `20` | Number of chunks embedded per API batch |
| `EMBEDDING_MAX_RETRIES` | `3` | Retry attempts for transient Gemini API failures |
| `CHUNK_MAX_CHARS` | `6000` | Maximum characters per code chunk before controlled splitting |
| `CHUNK_OVERLAP_LINES` | `5` | Line overlap when splitting oversized functions/modules |
| `MONGODB_URI` | *(empty)* | MongoDB Atlas connection string (`mongodb+srv://...`) |
| `MONGODB_DATABASE` | `codepath_ai` | MongoDB database name |
| `MONGODB_COLLECTION` | `code_chunks` | MongoDB collection storing chunk embeddings |
| `MONGODB_VECTOR_INDEX` | `code_chunks_vector_index` | Atlas Vector Search index name |
| `DEFAULT_SEARCH_TOP_K` | `5` | Default result limit for semantic search |
| `MAX_SEARCH_TOP_K` | `50` | Maximum allowed `top_k` per search request |

> **Note:** Never commit `.env` or real GitHub tokens to version control. Public repositories work without a token.

---

## Running the Backend

From `CodePath-AI/backend` (with the virtual environment activated):

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Once running:

- **Swagger UI (`/docs`):** http://127.0.0.1:8000/docs
- **ReDoc (`/redoc`):** http://127.0.0.1:8000/redoc

---

## API Endpoints

### 1. Health Check

- **Method & Path:** `GET /api/health`
- **Response (`200 OK`):**

```json
{
  "status": "healthy",
  "application": "CodePath AI"
}
```

### 2. Analyze / Ingest Repository

- **Method & Path:** `POST /api/repository/analyze`
- **Request Body:**

```json
{
  "repository_url": "https://github.com/psf/requests"
}
```

- **Example `curl` Request:**

```bash
curl -X POST "http://127.0.0.1:8000/api/repository/analyze" \
  -H "Content-Type: application/json" \
  -d '{"repository_url": "https://github.com/psf/requests"}'
```

- **Example Response (`200 OK`):**

```json
{
  "repository": {
    "id": "psf-requests-a1b2c3d4e5f6",
    "name": "requests",
    "owner": "psf",
    "url": "https://github.com/psf/requests",
    "default_branch": "main",
    "ingested_at": "2026-12-03T13:36:00.000000Z",
    "status": "completed"
  },
  "statistics": {
    "total_files": 76,
    "python_files": 34,
    "total_python_size_bytes": 195420
  },
  "python_files": [
    {
      "path": "src/requests/__init__.py",
      "name": "__init__.py",
      "size": 5067
    },
    {
      "path": "src/requests/api.py",
      "name": "api.py",
      "size": 6449
    }
  ],
  "directory_structure": {
    "src": {
      "requests": {
        "__init__.py": {
          "type": "file",
          "size": 5067
        },
        "api.py": {
          "type": "file",
          "size": 6449
        }
      }
    },
    "README.md": {
      "type": "file",
      "size": 9182
    }
  },
  "ingestion_status": "completed"
}
```

### 3. Retrieve Processed Repository Inventory

- **Method & Path:** `GET /api/repository/{repository_id}`
- **Description:** Loads the persisted `manifest.json` from `storage/repositories/{repository_id}/` without re-downloading from GitHub.
- **Example Request:**

```bash
curl "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6"
```

### 4. Run AST Static Code Analysis (Phase 2)

- **Method & Path:** `POST /api/repository/{repository_id}/analyze-code`
- **Description:** Parses all discovered Python files in the ingested repository using Python's `ast` module and persists `ast_analysis.json` in the repository workspace.
- **Example Request:**

```bash
curl -X POST "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6/analyze-code"
```

### 5. Retrieve AST Analysis Report (Phase 2)

- **Method & Path:** `GET /api/repository/{repository_id}/analysis`
- **Description:** Loads the persisted `ast_analysis.json` report without re-running analysis.
- **Example Request:**

```bash
curl "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6/analysis"
```

### 6. Retrieve Individual File AST Analysis (Phase 2)

- **Method & Path:** `GET /api/repository/{repository_id}/analysis/file?path=<relative_path>`
- **Description:** Returns the extracted module analysis for a single Python file in the analyzed repository.
- **Example Request:**

```bash
curl "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6/analysis/file?path=src/requests/api.py"
```

### 7. Dependency Graph & Relationship Analysis (Phase 3)

- `POST /api/repository/{repository_id}/analyze-graph` — Build and persist `dependency_graph.json` from AST analysis.
- `GET /api/repository/{repository_id}/graph` — Retrieve the persisted dependency graph JSON.
- `GET /api/repository/{repository_id}/graph/statistics` — Retrieve node/edge counts, degree rankings, and connected components.
- `GET /api/repository/{repository_id}/graph/node/{node_id}` — Explore incoming/outgoing relationships for a specific node.
- `GET /api/repository/{repository_id}/graph/traverse?start_node=...&algorithm=bfs|dfs` — Run BFS or DFS traversal.
- `GET /api/repository/{repository_id}/graph/shortest-path?source=...&target=...` — Find shortest call path in the function call graph.
- `GET /api/repository/{repository_id}/graph/cycles` — Detect circular module import dependencies.

### 8. Semantic Indexing & Vector Search (Phase 4)

Phase 4 separates AST-guided code chunking (`chunking_service.py`), Gemini embedding generation (`embedding_service.py`), MongoDB Atlas storage/search (`vector_store_service.py`), indexing orchestration (`indexing_service.py`), and repository-scoped search (`search_service.py`).

#### Configuring Gemini & MongoDB Atlas

1. **Gemini API Key:** Generate an API key in Google AI Studio and set `GEMINI_API_KEY` in `CodePath-AI/backend/.env`. The default model is `gemini-embedding-001` with `EMBEDDING_DIMENSIONS=768` (supports `1..3072` via Matryoshka truncation; uses `RETRIEVAL_DOCUMENT` for chunks and `RETRIEVAL_QUERY` for queries).
2. **MongoDB Atlas Cluster:** Create a cluster in MongoDB Atlas, create a database user, allow your IP in Network Access, and set `MONGODB_URI` in `CodePath-AI/backend/.env`.
3. **Create the Atlas Vector Search Index:**
   - In MongoDB Atlas, open your cluster → **Atlas Search** → **Create Search Index** → **JSON Editor** (on database `codepath_ai`, collection `code_chunks`).
   - Name the index `code_chunks_vector_index` (matching `MONGODB_VECTOR_INDEX`) and paste the definition from [docs/mongodb_vector_index.json](docs/mongodb_vector_index.json):

```json
{
  "fields": [
    {
      "type": "vector",
      "path": "embedding",
      "numDimensions": 768,
      "similarity": "cosine"
    },
    {
      "type": "filter",
      "path": "repository_id"
    },
    {
      "type": "filter",
      "path": "chunk_type"
    },
    {
      "type": "filter",
      "path": "file_path"
    }
  ]
}
```

   - Ensure `numDimensions` matches `EMBEDDING_DIMENSIONS` in `.env` and wait until the index status reaches `READY`.

#### Semantic Endpoints & Examples

- **Index Repository Code:** `POST /api/repository/{repository_id}/index-code`
  ```bash
  curl -X POST "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6/index-code"
  ```
- **Get Indexing Status:** `GET /api/repository/{repository_id}/index-status`
  ```bash
  curl "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6/index-status"
  ```
- **List Indexed Chunks:** `GET /api/repository/{repository_id}/indexed-chunks?page=1&page_size=20`
- **Semantic Code Search:** `POST /api/repository/{repository_id}/search`
  ```bash
  curl -X POST "http://127.0.0.1:8000/api/repository/psf-requests-a1b2c3d4e5f6/search" \
    -H "Content-Type: application/json" \
    -d '{"query": "Where is user authentication handled?", "top_k": 5}'
  ```
  Example response:
  ```json
  {
    "repository_id": "psf-requests-a1b2c3d4e5f6",
    "query": "Where is user authentication handled?",
    "top_k": 5,
    "results": [
      {
        "chunk_id": "psf-requests-a1b2c3d4e5f6::src/requests/auth.py::class::src.requests.auth.HTTPBasicAuth::68-105",
        "repository_id": "psf-requests-a1b2c3d4e5f6",
        "file_path": "src/requests/auth.py",
        "chunk_type": "class",
        "symbol_name": "HTTPBasicAuth",
        "qualified_name": "src.requests.auth.HTTPBasicAuth",
        "start_line": 68,
        "end_line": 105,
        "code": "class HTTPBasicAuth(AuthBase):\n    ...",
        "docstring": "Attaches HTTP Basic Authentication to the given Request object.",
        "similarity_score": 0.89
      }
    ],
    "total_results": 1,
    "message": null
  }
  ```

#### Known Limitations (Phase 4)

- Atlas Vector Search (`$vectorSearch`) requires a MongoDB Atlas deployment with a `READY` vector index; standard self-hosted MongoDB without Atlas Search cannot execute `$vectorSearch` queries.
- Changing `EMBEDDING_DIMENSIONS` requires updating the Atlas Vector Search index `numDimensions` and re-indexing affected repositories.
- No LLM explanation or RAG synthesis is performed in Phase 4 (reserved for Phase 5).

---

### 9. Dependency-Aware RAG, Onboarding & Frontend (Phases 5 & 6)

#### Phase 5 Endpoints (`gemini-2.5-flash` + MongoDB State Persistence)

- `GET /api/repositories` — Lists all persisted repositories from MongoDB `repositories` and local workspaces.
- `POST /api/repository/{repository_id}/ask` — Executes Atlas Vector Search + NetworkX BFS neighborhood expansion (depth 1–2) + `gemini-2.5-flash` grounded answer + Mermaid.js execution subgraph.
- `POST /api/repository/{repository_id}/explain-path` — Computes shortest NetworkX call path between `source` and `target`, extracts line snippets, and generates a step-by-step Gemini execution trace + Mermaid diagram.
- `GET /api/repository/{repository_id}/onboarding` — Generates (and caches) a Developer Onboarding Guide + architecture Mermaid diagram from AST stats and NetworkX hub modules.

#### Running the Frontend (`frontend/`)

```bash
cd CodePath-AI/frontend
cp .env.example .env
npm install
npm run dev
```

Open `http://localhost:5173` while the FastAPI backend is running on `http://127.0.0.1:8000`.

#### Deployment (Render + Vercel)

- **Backend (Render Free):** Configured via [render.yaml](render.yaml). Set `GEMINI_API_KEY` and `MONGODB_URI` in the Render dashboard.
- **Frontend (Vercel Free):** Root directory `frontend/`, configured via [frontend/vercel.json](frontend/vercel.json). Set `VITE_API_BASE_URL` to your Render backend URL.

---

## Running Automated Tests

From `CodePath-AI/backend`:

```bash
pytest -v
```

All tests use mocked HTTP transports and locally generated ZIP archives so they execute deterministically offline.
