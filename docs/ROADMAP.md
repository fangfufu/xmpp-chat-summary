# Implementation Roadmap

This roadmap outlines the phased execution plan for implementing
`xmpp-chat-summary`. Each phase is structured with concrete deliverables and
validation criteria.

**Status: All phases complete (2026-10-10).** Implemented across
`src/xmpp_chat_summary/` with 60 passing unit tests, `ruff`- and `mypy`-clean.
Note: `slixmpp` is pinned to `<1.9` — the 1.17+ Rust-based rewrite changed the
plugin layout and API; the implementation targets the stable 1.8.x API
(`xep_0313`/`xep_0045`/`xep_0280` plugins, manual reconnection).

______________________________________________________________________

## Phase 1: Foundation & Local Warehouse

**Objective**: Establish repository tooling, configuration management, and the
SQLite storage layer.

- [x] **1.1 Project Structure & Packaging**:
  - Setup `pyproject.toml` with dependencies (`slixmpp`, `httpx` or `openai`,
    `typer`, `rich`, `pydantic`, `pyyaml`).
  - Configure development tools (linting with `ruff`, formatting, type
    checking).
- [x] **1.2 Configuration Manager**:
  - Implement Pydantic schema for `config.yaml`.
  - Support environment variable overrides (e.g., `XMPP_PASSWORD`).
  - Add `xmpp-summary config validate` CLI command.
- [x] **1.3 SQLite Message Warehouse**:
  - Implement SQLite initialization script and repository layer (`database.py`).
  - CRUD operations for rooms, contacts, and messages.
  - Implement deduplication logic based on XEP-0359 `stanza-id` or content hash.
  - Unit tests for storage, deduplication, and time-range filtering.

______________________________________________________________________

## Phase 2: LLM Engine & Context Chunking (llama.cpp)

**Objective**: Build and verify the OpenAI-compatible client targeting the local
`llama.cpp` server.

- [x] **2.1 OpenAI-Compatible Connector**:
  - Lightweight async client calling `POST /v1/chat/completions`.
  - Configurable `base_url` (default `http://localhost:8080/v1`), dummy API key
    support, model selection, and temperature.
  - Add CLI command `xmpp-summary test-llm` to verify local server connectivity
    and latency.
- [x] **2.2 Token Budgeting & Chunking Pipeline**:
  - Token estimation utility (character/word heuristic or tiktoken-compatible
    estimator).
  - Conversation clustering: group messages by room/contact.
  - Hierarchical map-reduce chunker for conversations exceeding the model's
    context window (e.g. >4096 tokens).
- [x] **2.3 Prompt Engineering & Structured Parser**:
  - Implement system and user prompt templates.
  - Support both Markdown response extraction and JSON mode
    (`response_format: {"type": "json_object"}`).
  - Pydantic models for structured output parsing (Action Items, Mentions,
    Summary, Decisions).

______________________________________________________________________

## Phase 3: XMPP Ingestion Engine (slixmpp)

**Objective**: Implement the live XMPP client and MAM archive synchronization.

- [x] **3.1 Connection & Authentication**:
  - Asynchronous XMPP client using `slixmpp`.
  - Resource binding (e.g., `alice@domain.com/summarizer`).
  - Auto-reconnect and exponential backoff handling.
- [x] **3.2 Message Carbons (XEP-0280)**:
  - Enable Carbons on session start (`<enable xmlns='urn:xmpp:carbons:2'/>`).
  - Listen for `<received>` and `<sent>` carbon stanzas for 1-to-1 chats.
  - Filter out carbon loops and store normalized messages into the warehouse.
- [x] **3.3 MAM Archive Synchronization (XEP-0313)**:
  - Implement MAM querying for catch-up sync (`xmpp-summary sync`).
  - Result Set Management (`XEP-0059`) pagination to pull batches of historical
    stanzas.
  - MAM query for MUC channels (`XEP-0045`).
- [x] **3.4 MUC Group Monitoring (XEP-0045)**:
  - Auto-join configured group rooms listed in `config.yaml`.
  - Capture group discussions and strip join/leave/status noise.

______________________________________________________________________

## Phase 4: Delivery Channels & Daemon Mode

**Objective**: Connect all pieces into automated delivery and interactive CLI
workflows.

- [x] **4.1 Interactive CLI Reporting**:
  - Implement `xmpp-summary summarize` command.
  - Render visually appealing terminal outputs using `rich` (summary tables,
    action item checkboxes, mention alerts).
- [x] **4.2 File Export**:
  - Export summaries to dated Markdown files (`summaries/YYYY-MM-DD.md`) with
    frontmatter metadata.
  - JSON dump option for third-party script integrations.
- [x] **4.3 XMPP Self-Delivery**:
  - Functionality to send the generated digest back to the user's primary JID
    via XMPP.
- [x] **4.4 Daemon Mode & Scheduler**:
  - Background loop (`xmpp-summary daemon`).
  - Async scheduler (cron-like timer) to trigger daily summaries at the
    configured time (e.g. 08:00 AM).
  - Continuous live Carbons listening + periodic MAM sync verification.

______________________________________________________________________

## Phase 5: Hardening & Extensions

**Objective**: Reliability, error recovery, and future enhancements.

- [x] **5.1 Resilience & Recovery**:
  - Handle offline `llama.cpp` server (retry queue without dropping messages).
  - Handling large MUC spam bursts or automated bot floods.
- [x] **5.2 Interactive Bot Commands**:
  - Allow the user to message the summarizer resource directly
    (`/summary today`, `/status`, `/catchup`).
- [x] **5.3 Search & Query**:
  - CLI command `xmpp-summary search "<query>"` using SQLite Full-Text Search
    (FTS5).
