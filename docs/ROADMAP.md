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

- **The word-card picture-book line is retired.** The 绘本短视频 page, its routes, its task types and the older pipelines it used are removed. Fairy-tale comics are the only production flow.
- **Script confirmation is on by default.** After the storyboard, production pauses before any image is drawn. It can be switched off per production, or with `SCRIPT_CONFIRMATION=false`.
- **`.env` is the only configuration source.** The review proposed the reverse (the settings page owns the values, `.env` only seeds them). We chose `.env` instead: it is one file, it is never committed, and it cannot disagree with itself. The settings page became read-only, with each value's source and a *Check connections* button. Values older versions saved in the database are listed there as no longer applied, so nothing changes silently.

## What the review found

Most failures in real runs fell into a few groups:

| Symptom seen in real runs | Root cause |
|---|---|
| Missing canvas size, wrong auth header, wrong provider name in an error, model output cut off | **Configuration problems surface mid-run**, after money has been spent |
| Unclear which model or key is in effect | **Two configuration sources**: `.env` and the values that the settings page stores in the database |
| A story that never explained how the trick was found; the same stock opening for every story | **Nobody sees the script before the paid stages** |
| A step dispatched twice; report entries lost; a stuck job with no visible cause | **Parallel work on in-process threads and SQLite** without one owner per job |
| Errors such as "response is not an object" | **Errors are explained after the fact** by matching message text |

## Batch 1: small changes, quick wins (P0) — done

- [x] **No auto-reload by default.** `./run-web.sh` no longer reloads on code changes, so a `git pull` cannot restart a production mid-step. `./run-web.sh --dev` turns reload on.
- [x] **Check connection and preflight.** *Check connections* on the settings page sends one tiny real request to each provider (text and multimodal: a 64-token chat; image: list models, so nothing is drawn; narration: one word) and checks the canvas size and ffmpeg. A new production runs the same check first (cached for 30 minutes per configuration) and does not start if a required provider fails.
- [x] **Simpler navigation.** Story library → Production → Task center → Settings, with image generation under *Tools*. The word-card entry is gone.
- [x] **Documentation.** README has a three-step quick start, a configuration table and this roadmap.

## Batch 2: script confirmation (P0, on by default) — done

- [x] After the storyboard, production pauses at a `script_review` step and the production page shows:
  - every narration line, episode by episode,
  - the narration-only comprehension check,
  - the estimated images, narration characters, reviews and cost.

  **Confirm and draw** starts the paid steps; **Regenerate the script** plans the story again. Productions started before this change, or with the box unticked, run straight through.

## Batch 3: experience (P1) — done

- [x] **Typed provider errors.** Each client tags its errors where they happen (`provider_errors.py`: provider plus auth, quota, rate limit, model, truncated, timeout, network, server). The issue catalog reads the tag first, so the page names the right model and the right fix instead of guessing from words.
- [x] **Visible cost.** Optional `PRICE_*` settings. Every provider call records what it used (`provider_usage` table); each production shows the estimate next to actual use, with redraws listed separately.
- [x] **One configuration source.** See *Decisions*: `.env` only, with each setting's effective value and source on the settings page.
- [x] **One "needs your decision" inbox.** The task center groups everything waiting for a person (script review, rejected pages) under *Needs your decision*, each with a button that goes to it. A budget limit was not added: there is no spending cap to go over yet.

## Batch 4: maintainability (P2) — done

- [x] **Retire the old pipelines.** The word-card line, the per-episode and page-retry workbench pipelines, and the helpers and tests that only served them are deleted (about 15,600 lines). The production graph is the only way to make a video.
- [x] **Split the largest files.** `api/fairy_tale_routes.py` (2,440 lines) is now a facade over `api/fairy_tale/` (common, automatic, library, visual, story, jobs, delivery); the route table is identical. `picturebook/video_composer.py` (1,779 lines) is a facade over `video_render`, `video_timeline` and `video_packaging`.
- [x] **Audit concurrent writes.** `db/row_lock.py` locks a row before its JSON column is read and rewritten. Used for delivery reports, delivery status, script confirmation, the automation checkpoint and asset-reuse policy. Column-level ORM updates were already safe. Tests run the writers in parallel, and fail if a lock is removed.
- [x] **Provider contract tests.** `tests/test_provider_contracts.py` checks each client against responses shaped like its documented API: URL, auth header, body fields, `finish_reason`, retries on 429, and how 401/403/404/429/5xx are classified. These bodies are written from the API references, not recorded from real calls; the connection check is the live smoke test. They found one real bug: Google's per-minute 429 was reported as an empty account.
- [x] **Troubleshooting guide.** [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) is generated from `workbench/issue_catalog.py`; a test fails if it is out of date or an issue has no example.

## Next

- A spending cap per production that pauses for a decision when the estimate is exceeded.
- Record real provider responses (keys removed) to complement the documented-shape fixtures.

## Done recently (December 2026)

- Image tool: several models side by side, up to 16 reference images, history, partial edits with a brush, animated GIF and SVG output.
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
