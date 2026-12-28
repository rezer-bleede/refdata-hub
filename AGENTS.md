# AGENTS.md

## Cross-project delivery gates

Follow the globally configured `@issue-to-release` workflow for every file-changing task in this project. It supplements these project-specific constraints; it never waives them.

A semi-automated reference data and standardization service for global projects. The platform harmonizes common reference dimensions (marital status, education, nationality, employment status, and more) by semantically matching new raw values, routing them to reviewers for approval, and maintaining a central mapping repository.

## Setup Commands

### Docker Compose (Recommended)

```bash
# Start all services
docker compose up --build

# Access services
# - Reviewer UI: http://localhost:5274
# - API: http://localhost:8000
# - API Docs: http://localhost:8000/docs
# - PostgreSQL: localhost:5432
```

### Manual Backend Setup

```bash
cd api
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt
export REFDATA_DATABASE_URL="postgresql+psycopg://refdata:refdata@localhost:5432/refdata"
export REFDATA_CORS_ORIGINS="http://localhost:5274"
uvicorn app.main:app --reload --port 8000
```

### Manual Frontend Setup

```bash
cd reviewer-ui
npm install
export VITE_API_BASE_URL="http://localhost:8000"
npm run dev
```

## Testing Commands

### Backend Tests (Pytest)

```bash
cd api

# Run all tests
pytest

# Run with coverage
pytest --cov=app --cov-report=html

# Run specific test
pytest tests/test_matcher.py::test_default_uses_high_precision_name_similarity

# Run with verbose output
pytest -v

# Run integration tests only
pytest -m integration
```

### Frontend Tests (Vitest)

```bash
cd reviewer-ui

# Run all tests
npm test

# Run in watch mode
npm test -- --watch

# Run with coverage
npm test -- --coverage

# Run specific test file
npm test -- CanonicalLibraryPage.test.tsx
```

## Data Integrity Policy

- Do not seed or display synthetic, demo, dummy, or placeholder business data in
  the running application. Runtime dimensions, canonical values, entities,
  records, and source connections must come from real connected sources or
  explicit user actions.
- Startup may create schema and operational configuration only; it must not
  create domain records or example source connections.
- Synthetic data is allowed only in isolated automated tests. Documentation
  examples must be clearly labeled illustrative and must never be loaded into
  the application database.

## Code Style Guidelines

### Python (Backend)

- **PEP 8** style guide
- **Black** formatter (80-100 character line length)
- **Type hints** required for all functions
- **Docstrings** using Google style
- **Imports** grouped: stdlib, third-party, local

### TypeScript (Frontend)

- **ESLint** configuration in project root
- **Prettier** for formatting
- **Functional components** with hooks
- **TypeScript strict mode** enabled
- **No `any` types** allowed

## Commit Message Format

Follow [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>): <subject>

<body>

<footer>
```

**Types:**
- `feat` – New feature
- `fix` – Bug fix
- `docs` – Documentation changes
- `style` – Code style changes (formatting)
- `refactor` – Code refactoring
- `test` – Adding or updating tests
- `chore` – Maintenance tasks

**Examples:**
```
feat(matcher): add conservative normalized-name scoring

Rank spelling variants with normalized character and token-order similarity;
keep uncertain identity decisions in the human review queue.

Closes #123
```

```
fix(api): handle null values in canonical value attributes

Previously, null attributes would cause a 500 error. Now they're
properly handled and validated.

Fixes #456
```

## Project Structure

```
/refdata-hub
├── api/                          # FastAPI backend
│   ├── app/
│   │   ├── main.py               # Application entry point
│   │   ├── config.py             # Settings and configuration
│   │   ├── database.py           # Database engine and session
│   │   ├── models.py             # SQLModel database models
│   │   ├── schemas.py            # Pydantic schemas for API
│   │   ├── matcher.py            # Normalized name matching + optional LLM
│   │   ├── seeds.py              # Database seeding
│   │   ├── routes/               # API route handlers
│   │   │   ├── agent.py         # Agentic harmonization endpoints
│   │   │   ├── config.py        # System configuration endpoints
│   │   │   ├── reference.py     # Canonical values & dimensions
│   │   │   └── source.py       # Source connections & mappings
│   │   └── services/            # Business logic services
│   │       ├── agent.py         # LLM tool-calling agent engine
│   │       ├── config.py         # Configuration service
│   │       ├── dimensions.py     # Dimension management
│   │       └── source_connections.py # Source system operations
│   ├── requirements.txt          # Python dependencies
│   └── Dockerfile              # Backend container image
│
├── reviewer-ui/                 # React frontend
│   ├── src/
│   │   ├── main.tsx           # React application root
│   │   ├── App.tsx            # Main app component
│   │   ├── api.ts             # API client functions
│   │   ├── types.ts           # TypeScript type definitions
│   │   ├── themes.ts          # Theme definitions
│   │   ├── components/        # Reusable UI components
│   │   │   └── ui.tsx       # Form, button, card primitives
│   │   ├── pages/            # Page components
│   │   │   ├── DashboardPage.tsx
│   │   │   ├── CanonicalLibraryPage.tsx
│   │   │   ├── DimensionsPage.tsx
│   │   │   ├── DimensionRelationsPage.tsx
│   │   │   ├── ConnectionsPage.tsx
│   │   │   ├── SourceConnectionDetailPage.tsx
│   │   │   ├── FieldMappingsPage.tsx
│   │   │   ├── MatchInsightsPage.tsx
│   │   │   ├── SuggestionsPage.tsx
│   │   │   ├── MappingHistoryPage.tsx
│   │   │   └── SettingsPage.tsx
│   │   ├── state/             # React Context providers
│   │   │   └── AppStateContext.tsx
│   │   └── styles.css        # Global styles
│   ├── package.json           # Node dependencies
│   ├── vite.config.ts         # Vite configuration
│   └── Dockerfile            # Frontend container image
│
├── tests/                     # Test suites
│   ├── conftest.py            # Pytest configuration
│   ├── test_agent.py          # Agentic integration tests
│   ├── test_api.py            # API integration tests
│   ├── test_matcher.py        # Matcher unit tests
│   ├── test_config.py         # Configuration tests
│   ├── test_database_migrations.py
│   ├── test_source_connections.py
│   ├── test_value_mapping_io.py
│   └── test_mdm.py
│
├── docs/                     # Documentation
│   ├── assets/
│   │   ├── images/          # Logo + favicons (copied from branding/)
│   │   ├── javascripts/
│   │   │   ├── theme.js     # 12-palette switcher + mermaid loader
│   │   │   └── mermaid.min.js
│   │   └── stylesheets/
│   │       ├── tokens.css   # GENERATED — do not hand-edit
│   │       └── extra.css    # Component layer
│   ├── screenshots/         # Demo GIFs only
│   ├── architecture.md
│   ├── development.md
│   ├── database-schema.md
│   ├── api.md
│   ├── deployment.md
│   └── ...
│
├── overrides/                # Jinja overrides for the docs theme
│   ├── main.html            # Anti-flash theme script
│   ├── 404.html
│   └── partials/
│
├── scripts/
│   └── generate_docs_tokens.py
│
├── docker-compose.yml          # Multi-service orchestration
├── pytest.ini                 # Pytest configuration
├── mkdocs.yml                # Documentation site config
└── requirements-docs.txt    # Pinned MkDocs toolchain (used by CI)
```

## Documentation Site

The hosted site is <https://rezer-bleede.github.io/refdata-hub/>. It is built
from `docs/` with MkDocs Material and is deployed to GitHub Pages by
`.github/workflows/deploy-docs.yml` on every push to `main`.

```bash
# Local preview
pip install -r requirements-docs.txt
mkdocs serve

# Reproduce CI exactly (warnings are errors)
mkdocs build --strict
```

**The docs theme and the Reviewer UI share one design system.** The palette
tokens in `docs/stylesheets/tokens.css` are generated from
`reviewer-ui/src/styles.css`. If you change a palette in the app, regenerate:

```bash
python scripts/generate_docs_tokens.py
```

Do not hand-edit `tokens.css` — the next regeneration will discard your change.

### Gotchas that caused previous bugs

- `extra_css` / `extra_javascript` **must** be top-level keys in `mkdocs.yml`.
  Nested under `theme:` they are silently ignored — the files are copied into
  the output but never linked, and no warning is emitted. CI asserts these
  assets appear in `site/index.html`.
- MkDocs cannot read files above `docs_dir`. Linking `../CONTRIBUTING.md` from
  `nav` produces a 404 and only a WARNING. `docs/brand/` and
  `docs/screenshots/*.md` are internal process notes and are excluded via
  `exclude_docs`; Contributing/Changelog/LICENSE live in the repo root and are
  linked from the footer instead.
- Mermaid fences require `fence_div_format`. `fence_code_format` emits
  `<pre class="mermaid"><code>…</code></pre>`, which mermaid mis-parses and
  which breaks the re-render path in `theme.js`.
- Pages that live in a subdirectory (`use_directory_urls`) must reference
  images as `../screenshots/…`, not `screenshots/…`.

## Common Development Tasks

### Adding a New API Endpoint

1. Define Pydantic Schema in `api/app/schemas.py`
2. Define Route Handler in `api/app/routes/`
3. Register Router in `api/app/main.py`
4. Write Tests in `tests/test_api.py`

### Adding a New Frontend Page

1. Create Page Component in `reviewer-ui/src/pages/`
2. Add Type Definitions in `reviewer-ui/src/types.ts`
3. Add Route in `reviewer-ui/src/App.tsx`
4. Add API Function in `reviewer-ui/src/api.ts`

### Adding a New Canonical Dimension

1. Define dimension in UI or API
2. Add canonical values
3. Create field mappings to source systems
4. Review match insights

### Database Operations

```python
from sqlmodel import Session, select

# Create
session.add(new_value)
session.commit()

# Read
values = session.exec(
    select(CanonicalValue).where(
        CanonicalValue.dimension == "marital_status"
    )
).all()

# Update
value.canonical_label = "Unmarried"
session.add(value)
session.commit()

# Delete
session.delete(value)
session.commit()
```

### Semantic Matching Integration

```python
from ..matcher import SemanticMatcher

config = session.get(SystemConfig, 1)
canonical_values = session.exec(
    select(CanonicalValue).where(
        CanonicalValue.dimension == "marital_status"
    )
).all()

matcher = SemanticMatcher(config, canonical_values)
matches = matcher.rank("never married")
```

## Important Files

- `api/app/config.py` – System configuration settings
- `api/app/models.py` – SQLModel database models
- `api/app/matcher.py` – normalized-name similarity matching + optional LLM ranking
- `tests/conftest.py` – Test fixtures and database setup (uses in-memory SQLite)
- `docker-compose.yml` – Multi-service orchestration with PostgreSQL, Ollama, API, and UI
- `.github/workflows/deploy-docs.yml` – GitHub Actions for documentation deployment

## Tech Stack

- **Backend:** FastAPI (Python) with SQLModel/PostgreSQL
- **Frontend:** React 18 + Vite + Tailwind CSS
- **Matching:** RapidFuzz normalized-name similarity by default + optional OpenAI/Ollama LLM ranking; no embedding model or automatic mapping approvals
- **Testing:** Pytest (backend) + Vitest (frontend)
- **Infrastructure:** Docker Compose

## Issue tracking

Use Beads (`bd`) for new work. Start with `bd prime`; use `bd ready`, `bd create`, `bd show`, `bd update <id> --claim`, and `bd close <id>`. Existing Linear/GitHub issues remain historical; do not migrate or duplicate them.
