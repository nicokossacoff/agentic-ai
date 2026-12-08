# Agentic AI Roadmap

Personal learning repository for my **Agentic AI Roadmap**—combining Markdown note backups (from Bear), hands-on exercises/codelabs, and capstone milestone projects across Phases 0–4.

## Repository Structure

```text
agentic-ai/
├── notes/                              # Markdown backups of Bear notes (#Coding/Agentic AI)
│   ├── assets/                         # Exported images & diagrams
│   ├── phase-0-api-foundations/
│   ├── phase-1-single-agents-mcp/
│   ├── phase-2-multi-agent-a2a/
│   ├── phase-3-cloud-grounding/
│   └── phase-4-production-ops/
├── practice/                           # Scratch scripts, notebooks, & GEAR codelabs
│   ├── phase-0/
│   ├── phase-1/
│   ├── phase-2/
│   ├── phase-3/
│   └── phase-4/
├── milestones/                         # End-of-phase capstone applications
│   ├── phase-0-classifier-api/         # Async FastAPI + NN classifier + auth + SSE/webhooks + pytest
│   ├── phase-1-local-agent-mcp/        # Single ADK agent + custom Python tools + local MCP server
│   ├── phase-2-multi-agent-system/     # Orchestrator + ADK Graph Workflows + A2A + trajectory evals
│   └── phase-3-4-cloud-prod-agent/     # Docker + GCP (Cloud Run / Agent Engine) + memory/grounding + ops/security/evals
└── scripts/                            # Repo utilities (e.g., Bear export/backup helpers)
```

## Roadmap & Milestones

| Phase | Focus | Milestone Folder |
| :--- | :--- | :--- |
| **Phase 0** | APIs, FastAPI, Pydantic, `async`/`await`, Auth/OAuth, Resilience, SSE/Webhooks, `pytest` | `milestones/phase-0-classifier-api/` |
| **Phase 1** | Google ADK Core, Local Debugging (`adk web`), Custom Tools, MCP | `milestones/phase-1-local-agent-mcp/` |
| **Phase 2** | Sub-Agent Delegation, ADK 2.0 Graph Workflows, A2A Protocol, Local Trajectory Evals | `milestones/phase-2-multi-agent-system/` |
| **Phases 3 & 4** | Docker, Cloud Run & Vertex AI Agent Engine, Cloud SQL/Redis, Grounding, Rate Limiting, Tracing, IAM/Secret Manager/Model Armor, Cloud Evals | `milestones/phase-3-4-cloud-prod-agent/` |

## Dependency Management (`uv`)

Dependencies are organized in the root `pyproject.toml` using **`uv` dependency groups** (`dev`, `practice`, `phase-0`, `phase-1`, `phase-2`, `phase-3-4`).

```bash
# Create/sync virtual environment with all phase groups installed locally
uv sync --all-groups

# Add a dependency to a specific phase or shared group
uv add --group phase-0 fastapi uvicorn pydantic-settings httpx
uv add --group dev pytest pytest-asyncio ruff

# Install ONLY a single phase's dependencies (e.g., inside a Phase 3-4 Dockerfile)
uv sync --only-group phase-3-4

# Export a phase's locked dependencies to requirements.txt (if needed for `adk deploy`)
uv export --only-group phase-3-4 --no-hashes -o milestones/phase-3-4-cloud-prod-agent/requirements.txt

# Run scripts or tests inside the environment
uv run pytest
```
