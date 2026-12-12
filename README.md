# TaleToon

[![CI](https://github.com/guozhenling/taletoon/actions/workflows/ci.yml/badge.svg)](https://github.com/guozhenling/taletoon/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)

**An LLM-orchestrated production pipeline that turns public-domain fairy tales into narrated comic videos.**

You choose a story, such as *The Frog-Prince*, *Hansel and Gretel* or a book of the *Odyssey*. TaleToon then:

1. plans a faithful adaptation from the source text and splits it into episodes,
2. designs consistent characters,
3. lays out comic pages panel by panel,
4. generates the artwork,
5. writes and voices bilingual narration,
6. times subtitles,
7. renders a landscape video with `ffmpeg`.

Quality gates sit between the stages. Each gate checks the previous stage's output against a structured contract before the next stage is allowed to spend money on model calls.

---

## How it works

```mermaid
flowchart LR
    SRC[Story library<br/>public-domain texts] --> P1[Plan story<br/>beats + fact contract]
    P1 --> G1{Story<br/>quality gate}
    G1 --> P2[Storyboard<br/>episodes + frames]
    P2 --> G2{Storyboard gate}
    G2 --> P3[Character design<br/>sheets]
    P3 --> G3{Character gate<br/>multimodal review}
    G3 --> P4[Comic page<br/>layout]
    P4 --> G4{Page gate}
    G4 --> IMG[Panel images]
    G4 --> TTS[Narration TTS]
    IMG --> SUB[Subtitle timeline]
    TTS --> SUB
    SUB --> VID[ffmpeg compose]
    VID --> DEL[Localised delivery<br/>package]
```

Production runs as a **dependency graph of persisted nodes** (`picturebook/production_graph.py`), not as one long function. Each node, whether a page image, a TTS segment, a subtitle track or a video compose, is a database row with its own status, attempt count and output manifest. That gives the pipeline these properties:

- **Resumable.** A crash or restart picks up from the last succeeded node instead of starting over.
- **Retry by target.** A failed panel image can be regenerated without touching the rest of the episode.
- **Observable.** Every node emits events to the workbench task log, with secrets redacted.
- **Blocked, not broken.** When a quality gate fails, its downstream nodes are marked `blocked`, and the workbench shows the reason.

### Quality contracts

LLM output is never trusted blindly:

- **Source fidelity.** The plan carries a *fact contract* extracted from the source text, and every storyboard frame must cite the story beats it depicts.
- **Character contracts.** Each frame declares which characters must appear and which must not. A multimodal model reviews the generated pages against the character reference sheets.
- **One view model per production.** `picturebook/production_view.py` turns the node graph into what a person needs: a state, a one-line headline, seven stages, the single root-cause issue (steps blocked only by an upstream failure count as waiting), pages, files and a short activity feed. `workbench/issue_catalog.py` explains known failures in plain language with fix steps and one action. The production page, task center and series page render that payload and hold no status logic of their own.
- **Text tracks.** Bilingual subtitle and narration tracks are validated before audio is synthesised. For example, the English track may contain no CJK characters and no merged words, and no frame may be left without a subtitle.

### Interface

The workbench is server-rendered HTML that shares the *Workbench UI* design system with [Creator Assistant](https://github.com/guozhenling/creator-assistant): a light, neutral layout with one teal accent and fixed status colours.

- **English by default, 中文 one click away.** Pages are written in Chinese, the source locale, and an exact-match dictionary translates them in the browser. Matching works on whole text nodes, so user content such as story titles is never rewritten. `tests/test_ui_i18n.py` renders every page and fails if a static string has no English translation.
- **Readable status.** Background tasks show human stage names, relative times and grouped failures. Raw node IDs sit behind a disclosure.

## Tech

Python 3.11+, FastAPI, SQLAlchemy 2 and Alembic, Pydantic v2, Pillow, and ffmpeg. Model providers are pluggable OpenAI-compatible endpoints for chat, image generation and TTS (Google Cloud Text-to-Speech is also supported natively), plus a multimodal reviewer. The provider clients are injectable, so the whole pipeline runs in tests without any network access.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env        # add API keys for the providers you want to use

./run-web.sh                # http://127.0.0.1:8000  (API docs at /docs; PORT=… to change)
./run-web.sh --reset-db     # start over: old DB + outputs/ moved to work/backups/<time>/
```

`ffmpeg` must be on your `PATH` for video rendering. Without API keys you can still browse the story library and the workbench. A generation step that needs a missing provider fails with an explicit error on its node.

## Development

```bash
pytest -n auto              # ~930 tests, provider calls mocked, network blocked
ruff check . && ruff format --check .
```

CI runs lint plus the test suite on Python 3.11, 3.12 and 3.13.

```
src/taletoon/
  story_library/   public-domain catalog, source documents, fidelity checks, series
  picturebook/     planning, quality gates, production graph, image / TTS / video services
  image_generation/ image provider client
  multimodal/      multimodal review client
  llm/             chat client
  workbench/       background task runner (composed from per-domain mixins in task_runner/)
  db/              SQLAlchemy models and repositories
  api/             FastAPI routes and server-rendered workbench pages
migrations/        Alembic
```

## Notes

- The bundled texts in `story_library/seed_catalog/snapshots/` are public-domain editions from [Project Gutenberg](https://www.gutenberg.org/). Each file keeps its original Project Gutenberg header and license.
- The workbench UI is in Simplified Chinese, because the target audience is Chinese-speaking families learning English. Narration can be bilingual.
- Background tasks run in in-process threads with persisted, resumable production nodes. `WorkbenchTaskRunner` is composed from ten focused mixins (`workbench/task_runner/`), one per task family.

## Related

[Creator Assistant](https://github.com/guozhenling/creator-assistant) is a sibling project. It is a creator-analytics pipeline that turns competitor content into a 30-day content plan.
