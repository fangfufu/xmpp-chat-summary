# xmpp-chat-summary

An intelligent, privacy-first tool to monitor and summarize your XMPP chats
using a local or remote OpenAI-compatible LLM (such as a local `llama.cpp`
server).

______________________________________________________________________

## Highlights

- **Direct XMPP Client**: Connects natively to your XMPP server (e.g., Prosody
  or ejabberd) using modern standards:
  - **[XEP-0280 (Message Carbons)](https://xmpp.org/extensions/xep-0280.html)**
    for live, passive capture of 1-to-1 incoming and outgoing messages.
  - **[XEP-0313 (MAM)](https://xmpp.org/extensions/xep-0313.html)** for catching
    up on missed history or querying Multi-User Chat (MUC) archives.
  - **[XEP-0045 (MUC)](https://xmpp.org/extensions/xep-0045.html)** to monitor
    group channels and team rooms.
- **Local AI Privacy**: Optimized for a local **`llama.cpp` HTTP server**
  (`llama-server` at `http://localhost:8080/v1`) via the OpenAI-compatible
  `/v1/chat/completions` API. No chat logs ever need to leave your machine.
- **Context-Aware Token Budgeting**: Automatically partitions and summarizes
  long conversations across rooms/contacts to fit cleanly into local model
  context windows.
- **Local SQLite Warehouse**: Stores deduplicated messages using XEP-0359 stanza
  IDs, enabling offline summarization, re-summarizing with different prompts,
  and historical analysis.
- **Multi-Channel Delivery**: View summaries in the terminal with `rich`, save
  dated Markdown reports, or receive the daily digest sent directly to your
  primary JID as an XMPP message.

______________________________________________________________________

## Project Documentation

Detailed design documents, specifications, execution roadmaps, and tutorials are
available in the [`docs/`](docs/) folder:

- **[Step-by-Step Configuration Tutorial](docs/CONFIGURATION.md)**: End-to-end
  setup guide for XMPP accounts, LLM endpoints, storage, scheduling, and systemd
  deployment.
- **[System Architecture](docs/ARCHITECTURE.md)**: Deep dive into the ingestion
  pipeline, XEP protocol details, SQLite schema, and map-reduce context
  chunking.
- **[Functional & Technical Specification](docs/SPECIFICATION.md)**: CLI
  interface (`sync`, `summarize`, `daemon`), configuration file options, prompt
  templates, and structured JSON schemas.
- **[Implementation Roadmap](docs/ROADMAP.md)**: Step-by-step development phases
  from foundational storage to automated daily briefings.
- **[Configuration Template](config.example.yaml)**: Annotated example
  configuration file for easy setup.

______________________________________________________________________

## Quick Concept Overview

### 0. Quick Setup Wizard

```bash
# Run the interactive autoconfiguration wizard
xmpp-summary init
# Or via standalone script: python scripts/autoconfig.py
```

### 1. Daily Briefing Generation (On-Demand)

```bash
# Query MAM archives for the past 24h, process with local llama.cpp, and output summary
xmpp-summary summarize --since "24 hours ago"
```

### 2. Live Monitoring Daemon

```bash
# Run in the background: captures live Carbons and MUCs, generates scheduled daily briefings
xmpp-summary daemon --config ~/.config/xmpp-summary/config.yaml
```

______________________________________________________________________

## License

GNU General Public License v3.0 (see [LICENSE](LICENSE)).
