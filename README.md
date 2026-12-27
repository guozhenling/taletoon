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
    G2 --> OK{{You confirm<br/>the script}}
    OK --> P3[Character design<br/>sheets]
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
- **Nothing paid before you agree.** After the storyboard, production stops at a *script review*: every narration line, the narration-only comprehension check, and the estimated number of images, narration characters and reviews (with cost, if you set prices). Characters and pages are drawn only after **Confirm and draw**. Untick *Let me confirm the script first* when starting a production to run straight through, or set `SCRIPT_CONFIRMATION=false`.
- **Checked before it starts.** A new production first sends one tiny request to each provider. If a required one fails, it does not start, and the reason is shown in plain words.

### Quality contracts

LLM output is never trusted blindly:

- **Source fidelity.** The plan carries a *fact contract* extracted from the source text, and every storyboard frame must cite the story beats it depicts.
- **Story clarity.** The finished video reads only the narration aloud, so the story logic has to live there. The planner reads the full source text and records each beat's *key details*: setup, clue, inference (with a question a viewer should be able to answer) and payoff. Storyboard frames must state these in their narration. A narration-only check then asks a model to answer those questions from the narration alone, rewrites the narration once if it cannot, and blocks the plan if the story still cannot be followed (`picturebook/story_clarity.py`).
- **Character contracts.** Each frame declares which characters must appear and which must not. A multimodal model reviews every panel at full resolution against labelled character reference sheets. Identity problems (wrong character, missing character, wrong face or signature trait) fail the page. Pose, angle and lighting differences are only warnings. A page that is still rejected after one automatic redraw waits for a person: *Redraw this page* or *Use this page*.
- **One view model per production.** `picturebook/production_view.py` turns the node graph into what a person needs: a state, a one-line headline, seven stages, the single root-cause issue (steps blocked only by an upstream failure count as waiting), pages, files and a short activity feed. `workbench/issue_catalog.py` explains known failures in plain language with fix steps and one action. The production page, task center and series page render that payload and hold no status logic of their own.
- **Text tracks.** Bilingual subtitle and narration tracks are validated before audio is synthesised. For example, the English track may contain no CJK characters and no merged words, and no frame may be left without a subtitle.

### Interface

The workbench is server-rendered HTML that shares the *Workbench UI* design system with [Creator Assistant](https://github.com/guozhenling/creator-assistant): a light, neutral layout with one teal accent and fixed status colours.

- **English by default, 中文 one click away.** Pages are written in Chinese, the source locale, and an exact-match dictionary translates them in the browser. Matching works on whole text nodes, so user content such as story titles is never rewritten. `tests/test_ui_i18n.py` renders every page and fails if a static string has no English translation.
- **Readable status.** Background tasks show human stage names, relative times and grouped failures. Raw node IDs sit behind a disclosure.

## Tech

Python 3.11+, FastAPI, SQLAlchemy 2 and Alembic, Pydantic v2, Pillow, and ffmpeg. Model providers are pluggable OpenAI-compatible endpoints for chat, image generation and TTS (Google Cloud Text-to-Speech is also supported natively), plus a multimodal reviewer. The provider clients are injectable, so the whole pipeline runs in tests without any network access.

## Quick start

Three steps, from a fresh clone to the workbench:

```bash
# 1. Install (Python 3.11+ and ffmpeg on your PATH)
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

# 2. Configure: copy the template, then fill in the keys described below
cp .env.example .env

# 3. Run
chmod +x run-web.sh         # once, if your checkout lost the executable bit
./run-web.sh                # opens http://127.0.0.1:8000  (PORT=… to change; API docs at /docs)
```

In the workbench, open **Story library**, pick a story and start a production. Watch it on its production page. Downloads are named after the story, the episode and the version, for example `Ali Cogia and the Jar of Olives - Episode 01 - English.mp4`; a second production of the same story adds `Production 2`. Pictures from the image tool are named after the prompt, the model and the time.

`./run-web.sh --dev` reloads on code changes; plain `./run-web.sh` does not, so a `git pull` never restarts a running production. `./run-web.sh --reset-db` starts over. It moves the old database and `outputs/` to `work/backups/<time>/`. Without API keys you can still browse the story library. A step that needs a missing provider stops with a plain-language explanation on the production page.

After `git pull`, restart `./run-web.sh`. If a production was interrupted, open it and press **Continue**: interrupted steps are queued again, and finished steps are kept.

### Configuration

All settings live in `.env`, and nowhere else. Most are read when a step starts, so an edit usually applies to the next step without a restart. The **Image generation** tool is where to compare models before changing `IMAGE_MODEL`: one prompt, up to 16 reference images, several models side by side, with a history you can repeat from (kept in `outputs/generated-images`). It can also redraw only a painted part of an image, and make animated GIFs and SVGs with GPT Image 2.6 or later. The **Settings** page is read-only: it shows each setting's effective value and where it came from (keys only as set / not set), and **Check connections** sends one tiny real request to each provider and says what passed and how to fix what failed. Values that older versions saved from the settings page are listed there as no longer applied.

| What | Variables | Needed? |
|---|---|---|
| Text model (planning, storyboard, checks) | `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | Required |
| Image model (character sheets, comic pages, cover) | `IMAGE_BASE_URL`, `IMAGE_MODEL`, `IMAGE_API_KEY`, `IMAGE_CANVAS_SIZE` | Required |
| Where downloads go | `IMAGE_DOWNLOAD_DIR`, `VIDEO_DOWNLOAD_DIR` | Optional: a folder that **Download** saves to directly (videos in one subfolder per story). Empty: the browser decides |
| Models offered on the image tool page | `IMAGE_MODELS` (comma separated) | Optional: productions always use `IMAGE_MODEL` |
| Narration (OpenAI-compatible or Google Cloud TTS) | `TTS_PROVIDER`, `TTS_BASE_URL`, `TTS_MODEL`, `TTS_API_KEY` | Required |
| Multimodal reviewer (character consistency) | `MULTIMODAL_BASE_URL`, `MULTIMODAL_MODEL`, `MULTIMODAL_API_KEY` | Recommended: without it pages are not reviewed |
| Output limit for planning calls | `LLM_MAX_OUTPUT_TOKENS` (default 16000) | Lower it if your model rejects long outputs |
| Parallelism | `IMAGE_CONCURRENCY` (default 3), `TTS_CONCURRENCY` (default 5) | Optional: set both to `1` for one step at a time |
| Script review and preflight | `SCRIPT_CONFIRMATION` (default `true`), `PREFLIGHT_CHECK` (default `true`) | Optional |
| Prices, for cost estimates | `PRICE_IMAGE`, `PRICE_TTS_PER_1K_CHARS`, `PRICE_REVIEW`, `PRICE_TEXT_PER_1K_TOKENS`, `PRICE_CURRENCY` | Optional: without them, counts are shown without money |

Each production page shows the estimate next to what was actually used, from every provider call (images, narration characters, reviews, text tokens), with redraws listed separately. Steps waiting for a person, a script to confirm or a rejected page, are grouped under **Needs your decision** in the task center.

When something fails, the production page says what happened, how to fix it and offers one button to continue. [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) lists every case; it is generated from the same catalog the page uses.

`IMAGE_CANVAS_SIZE` is the 16:9 size to request for comic pages; `2048x1152` is a good value. GPT Image 2 and later only accept edges that are multiples of 16, so for those models every requested size (pages, covers, the image tool) is replaced by the closest accepted size of the same shape, for example 1920x1080 by 2048x1152. The finished pages and video stay 1920x1080. Switching between these models needs no size change.

Providers are OpenAI-compatible endpoints with `Authorization: Bearer`. The one exception is Google Cloud TTS, which uses its native API when `TTS_PROVIDER` points to it.

## Development

```bash
pytest -n auto              # ~970 tests, provider calls mocked, network blocked
ruff check . && ruff format --check .
```

CI runs lint plus the test suite on Python 3.11, 3.12 and 3.13. Provider clients are pinned by contract tests against responses shaped like each documented API (`tests/test_provider_contracts.py`; written from the API references, not recorded). After changing `workbench/issue_catalog.py`, run `python -m taletoon.workbench.troubleshooting_doc --write`.

```
src/taletoon/
  story_library/   public-domain catalog, source documents, fidelity checks, series
  picturebook/     planning, quality gates, production graph, image / TTS / video services
  image_generation/ image provider client
  multimodal/      multimodal review client
  llm/             chat client
  workbench/       background task runner (composed from per-domain mixins in task_runner/)
  db/              SQLAlchemy models and repositories (row_lock.py: safe shared JSON writes)
  api/             FastAPI routes (fairy_tale/: one module per resource) and server-rendered pages
migrations/        Alembic
```

## Roadmap

[`docs/ROADMAP.md`](docs/ROADMAP.md) records a first-principles review of the whole flow and the four batches that came out of it (easy to start, little waste, recoverable, easy to change). All four are done: the word-card picture-book line (绘本短视频) is retired, so fairy-tale comics are the only production flow, and script confirmation is on by default.

## Notes

- The bundled texts in `story_library/seed_catalog/snapshots/` are public-domain editions from [Project Gutenberg](https://www.gutenberg.org/). Each file keeps its original Project Gutenberg header and license.
- The workbench UI is in Simplified Chinese, because the target audience is Chinese-speaking families learning English. Narration can be bilingual.
- Background tasks run in in-process threads with persisted, resumable production nodes. `WorkbenchTaskRunner` is composed from nine focused mixins (`workbench/task_runner/`), one per task family.

## Related

[Creator Assistant](https://github.com/guozhenling/creator-assistant) is a sibling project. It is a creator-analytics pipeline that turns competitor content into a 30-day content plan.
