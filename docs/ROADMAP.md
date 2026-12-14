# Roadmap

Last reviewed: 2026-12-14.

TaleToon has one job: turn a chosen story into a bilingual video that is ready to publish. This roadmap comes from a first-principles review of the whole flow, and from the failures seen in real production runs. Every item serves one of four goals:

| Goal | What it means |
|---|---|
| **Easy to start** | Few steps from a fresh clone to the first video. |
| **Little waste** | Paid model calls end up in the final video. Problems show up before the image and voice spend starts. |
| **Recoverable** | Every failure says what went wrong in plain words, and one action resumes the job. |
| **Easy to change** | Changing one behaviour means editing one place. |

## Decisions

- **The word-card picture-book line is retired.** The 绘本短视频 page, its routes, its task types and the older pipelines it uses will be removed. Fairy-tale comics are the only production flow.
- **Script confirmation is on by default.** After the storyboard is generated, production pauses before any image is drawn. It can be switched off per production.

## What the review found

Most failures in real runs fell into a few groups:

| Symptom seen in real runs | Root cause |
|---|---|
| Missing canvas size, wrong auth header, wrong provider name in an error, model output cut off | **Configuration problems surface mid-run**, after money has been spent |
| Unclear which model or key is in effect | **Two configuration sources**: `.env` and the values that the settings page stores in the database |
| A story that never explained how the trick was found; the same stock opening for every story | **Nobody sees the script before the paid stages** |
| A step dispatched twice; report entries lost; a stuck job with no visible cause | **Parallel work on in-process threads and SQLite** without one owner per job |
| Errors such as "response is not an object" | **Errors are explained after the fact** by matching message text |

## Batch 1: small changes, quick wins (P0)

- [ ] **No auto-reload by default.** `run-web.sh` currently runs uvicorn with `--reload`, so a `git pull` during a production restarts the server and interrupts paid steps. Plan: reload only with `./run-web.sh --dev`.
- [ ] **Check connection and preflight.** Add a settings-page button that sends one tiny real request to each provider (text, image, TTS, multimodal) and lists what passed, what failed and how to fix it. A new production runs the same check first and does not start if a required provider fails.
- [ ] **Simpler navigation.** The menu becomes Story library → Production → Task center → Settings. The word-card picture-book entry is removed. Image generation moves under a Tools group.
- [x] **Documentation.** README gets a three-step quick start, a configuration table and this roadmap.

## Batch 2: script confirmation (P0, on by default)

- [ ] After the storyboard, production pauses and shows:
  - a narration-only read-through,
  - the narration-only comprehension check (from `picturebook/story_clarity.py`),
  - the estimated number of images and the cost.

  Images are drawn only after confirmation. Production can also be set to run straight through.

## Batch 3: experience (P1)

- [ ] **Typed provider errors.** Each provider client raises auth, quota, model-not-found, truncated, timeout or rate-limit errors, naming the provider. The issue catalog maps these codes instead of matching message text.
- [ ] **Visible cost.** A price table in settings. Each production shows its estimated and actual cost, with redraws and retries listed separately.
- [ ] **One configuration source.** Keys and models are managed on the settings page, and `.env` only seeds them. Each setting shows its effective value and where that value comes from.
- [ ] **One "needs your decision" inbox.** The two-button pattern used for rejected pages extends to script confirmation and to going over budget. The task center lists everything that is waiting for a person.

## Batch 4: maintainability (P2)

- [ ] **Retire the old pipelines.** Delete the word-card picture-book line and the legacy `submit_*` paths: there are 17 today across three generations of pipelines. The production graph becomes the only way to make a video.
- [ ] **Split the largest files.** Split `api/fairy_tale_routes.py` (about 2,400 lines) by resource, and `picturebook/video_composer.py` (about 2,100 lines) into timeline, render and packaging.
- [ ] **Audit concurrent writes.** Every place that reads a whole JSON column, changes it and writes it back gets a row lock or per-entry rows, plus a concurrency test. Examples: delivery manifests and task results.
- [ ] **Contract tests against real provider responses.** Recorded responses (without keys) cover header schemes, `finish_reason`, 429 and 5xx. The connection check doubles as a smoke test.
- [ ] **Troubleshooting guide.** Generate it from `workbench/issue_catalog.py`, so the guide and the in-app explanations never disagree.

## Done recently (December 2026)

- Page images and narration are produced in parallel (`IMAGE_CONCURRENCY`, `TTS_CONCURRENCY`).
- A production job has exactly one scheduling loop, and each step is claimed atomically.
- Character review:
  - each panel is checked at full resolution against labelled reference sheets;
  - identity problems fail the page, and minor differences are warnings;
  - a person can accept or redraw a rejected page.
- Story clarity:
  - the planner reads the full source;
  - beats carry key details: setup, clue, inference and payoff;
  - narration must state them;
  - a narration-only comprehension check blocks plans that cannot be followed.
- Each story gets its own intro line in English and Chinese. Stock "long ago, in a faraway land" openings are rejected.
- Downloads are named after the story, the production number, the episode and the version.
- Truncated model output is reported plainly, and `LLM_MAX_OUTPUT_TOKENS` sets the output limit.
