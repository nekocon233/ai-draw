# AGENTS.md

## Project Conventions

- Treat Docker as the source of truth for deployable builds.
- `docker-compose.yml` deploys through `DOCKER_HOST=ssh://nekocon-server`. On the development machine itself, the SSH alias `nekocon-server` is mapped to `127.0.0.1` in `~/.ssh/config`, so the same task deploys to the local Docker Engine. From another machine, that alias points at the real server. Do not add a second, parallel local Compose path.
- Deployment uses the complete current worktree, including uncommitted files. Inspect `git status` and `git diff`, preserve unrelated user changes, and never revert them.
- `docker compose build` does not restart services or refresh the `frontend-dist` volume consumed by Caddy.
- After implementation changes and local verification, run the VS Code task `deploy: remote` before reporting completion. Documentation-only changes do not require rebuilding the application image.
- The direct equivalent (Linux shell on the dev machine) is `DOCKER_HOST=ssh://nekocon-server docker compose down; docker volume rm --force ai-draw_frontend-dist; docker compose build; docker compose up -d`. On Windows PowerShell, set `$env:DOCKER_HOST="ssh://nekocon-server"` first.
- Deployment removes only `frontend-dist`. Preserve `postgres_data`, `uploads-data`, and `huggingface-cache` unless the user explicitly requests destructive cleanup.
- Manual production testing is normally performed at `https://aidraw.nekocon.cn/`.

## Creative feedback and film production

- When the user points out a problem, first identify the workflow decision that allowed it and how to prevent a repeat. Keep the work itself unchanged unless the user asks for a revision. Answer questions about available tools or process without taking them as requests to create assets, change settings or start a job.
- For films, animation and feedback on creative stages, read [film-preproduction](.agents/skills/film-preproduction/SKILL.md) and check the film's review record before planning, writing production scripts or selecting tools. This applies across image generation, ai-draw, Blender, local scripts and other sessions.
- “Make a 3D video” specifies a goal. For a new film, draw the 2D concept art, character designs and front/profile/back sheets, environment concept and layout first. Stop for user approval A before storyboarding. Stop for B on the storyboard before any 3D build, including test scripts and turnarounds. Stop for C on matching static shots before animation, voice work or video generation. Check the actual version and the user's decision at each handoff. Never default to self-approval or treat a pending question as consent. Honor explicit, scoped exceptions and standalone requests without expanding them.
- At stage 06, including rebuilds, follow [asset selection](.agents/skills/film-preproduction/references/asset-first.md) before writing or running modeling scripts, invoking generators or building a scene. Check supplied and local assets and prior approved methods, search externally for gaps when allowed, then report the chosen source and reuse, adaptation or new-build rationale per component. Prioritize mature editable head, body and hand meshes for character close-ups. Code reuse alone does not count as mesh reuse. Verify the chosen assets in the saved project and key shots at C.
- For character modeling, likeness feedback and revisions, follow [character close-up checks](.agents/skills/film-preproduction/references/character-closeups.md). Compare the original art, selected features and demanding shots. Check shared defects before offering variants and recheck prior decisions after edits. A local choice or compliment never approves the whole film stage.

## Project Overview

- ai-draw is a browser-based AI image/video generation and asset-processing workspace.
- The backend dispatches generation to ComfyUI and OpenAI-compatible image APIs; all text/vision LLM calls use the Codex proxy.
- The frontend is a React chat-style application with generation history, editing, media processing, and export tools.
- Authentication is mandatory in the current UI. JWT-authenticated user, session, message, configuration, and media metadata are persisted in PostgreSQL.
- Long-running generation executes inside the FastAPI process and reports state/results through WebSocket messages.

## Runtime Model

- `AIDrawService` is the process-global composition root. `server/generation/TaskManager` manages generation slots with immutable user/session/message/task identity and explicit lifecycle phases: single-slot when only the local ComfyUI is configured, and dynamic per-pool concurrency when `COMFYUI_EXTRA_NODES` adds LAN GPU workers (same-session/same-message remain mutually exclusive; cloud workflows do not consume GPU slots). `comfyui/node_pool.py` coordinates multi-GPU scheduling, `gpu-broker` VRAM/game/load/lease avoidance, batch splitting across idle cards with deterministic index/seed ordering, and automatic fallback to the local primary node. See `docs/remote_gpu_node.md`. Generation events and snapshots remain isolated by user.
- `POST /api/media/generate` schedules work through FastAPI `BackgroundTasks` and returns immediately. There is no durable queue, Redis worker, or retry worker for generation.
- Style transfer is the one exception: its `style_candidates` rows are a durable queue worked by `server/style/runner.py` inside the FastAPI process (started and stopped in the lifespan). It runs up to two GPT Image calls at a time, takes turns between users, never uses the generation slot, and puts `running` rows back to `queued` on startup. See the Style Transfer section.
- Restarting the backend loses active generation tasks. `/api/media/stop` checks task ownership and accepts an optional `task_id`; stopping during result persistence returns 409.
- Stopping sampling preserves completed artifacts: the coordinator appends them with seeds before emitting `generation_cancelled`; cancelled snapshots carry partial results. Ordinary provider failures still discard uncommitted artifacts. Consecutive identical submissions reuse the last round with `append_results`; immutable task context carries the append mode and result offset, and persistence appends idempotently. The `aidraw` CLI applies the same rule, except that fixed seeds do not make a request different (`tools/aidraw/aidraw_cli/generate.py`, `find_repeat_round`). Explicit edit-and-regenerate keeps replacement semantics.
- `StateEvent` captures task identity before delivery. Private events require a user recipient; only explicitly allowed public service fields may broadcast. Prompt activity is tracked per user.

## Tech Stack

- Deploy build: Node 22 frontend stage and Python 3.10 backend/runtime stages.
- Backend: FastAPI, Uvicorn, SQLAlchemy 2.0, PostgreSQL 15, Pydantic v2, pydantic-settings, JWT via `python-jose`, WebSocket.
- AI integrations: ComfyUI, OpenAI-compatible APIs, the Codex proxy, and a latent PixelLab implementation that is not exposed by current workflow metadata.
- Media processing: Pillow, OpenCV headless, ffmpeg, rembg, transparent-background/InSPyReNet, BiRefNet, PyTorch.
- Frontend: React 19, TypeScript 5.9, Zustand 5, Ant Design 6, Axios, Vite 7.

## Backend Architecture

- `server/main.py`: FastAPI app, lifespan, CORS, exception handlers, `/api` router mounting, `/ws`, `/uploads`, and `/health`.
- `server/api/generation.py`: authenticated generation, last-task and stop endpoints mounted under `/api/media`; ownership validation stays at the HTTP boundary.
- `server/api/media.py`: reference image and motion-video upload, video-frame processing/export, background removal and image upscaling; composes the generation router.
- `server/api/prompt.py`: authenticated prompt generation, server-maintained prompt presets (`GET /api/prompt/presets`), image analysis, and ordered motion-reference analysis under `/api/prompt`. Presets describe the task only; painting style belongs to the selected LoRA. Every preset ends with "。": the selected preset is shown above the input, sent as `prompt_preset`, and `GenerationParameters.for_provider()` prepends it to the user's description only for validation and provider calls.
- `server/api/service.py`: public status/workflow metadata plus authenticated service controls under `/api/service`.
- `server/api/user.py`: `/api/auth`, `/api/config/user`, history persistence, and reference-image routes.
- `server/api/session.py`: `/api/chat/sessions`, session configuration, pinning, title summarization, message editing, round deletion, and the per-round outline (`GET /api/chat/sessions/{id}/outline`: prompt excerpt, preset title, workflow and first result URLs; it loads only those columns because legacy reference columns can hold base64).
- `server/api/style.py`: style transfer projects, reference groups, targets, run and stop under `/api/style` (see Style Transfer).
- `server/api/__init__.py`: registers all REST routers under the `/api` prefix supplied by `server/main.py`.
- `server/schemas.py`: shared request/response models, including generation payloads.
- `server/ai_draw_service.py`: application composition, service controls, prompt generation and ComfyUI utility facade.
- `server/generation/`: task lifecycle, coordinator, provider registry/adapters, workflow catalog, artifact storage, result persistence and explicit event contracts. See `docs/architecture.md`.
- Use `get_ai_draw_service()` with FastAPI `Depends` rather than constructing another service instance.

## API And Authentication

- Public endpoints are `/api/auth/register`, `/api/auth/login`, `/api/service/status`, `/api/service/workflows`, `/api/service/workflow/defaults`, and `/health`.
- Registration requires the configured `INVITE_CODE`.
- Browser login lasts 30 days per signing. The frontend starts renewing in the final 7 days, and a still-valid legacy JWT is upgraded when the page opens. `/api/auth/refresh` requires the signed browser JWT and, for upgraded sessions, the matching HttpOnly renewal cookie. `/api/auth/logout` revokes that browser session. Agent PATs retain their own lifetime and revocation.
- Media, prompt, chat/session, user-config, reference-image, service-control, and WebSocket operations require authentication.
- `server/auth.py` provides `get_current_user` and `get_current_user_optional`; the optional dependency is currently unused by routes.
- The frontend presents a non-closable login/register modal when no valid JWT is available. Guest persistence branches remain in older frontend helpers but are not an active product mode.
- Use existing auth dependencies rather than parsing JWTs manually in route handlers.
- `server/middleware/error_handler.py` defines the preferred structured error envelope, but routes also use normal FastAPI `HTTPException` responses. Frontend code must continue handling both structured errors and `{"detail": "..."}`.

## Data Model And Schema Changes

- `User`: account data.
- `BrowserSession`: renewable browser login with a hashed cookie credential, server-side expiry and revocation. Startup `create_all()` adds this table to existing deployments.
- `UserConfig`: per-user workflow and UI defaults.
- `ChatSession`: conversation metadata, pin state, and saved generation configuration.
- `ChatSessionGroup`: user-owned single-level project groups with pin/collapse state and optional `system_key` (partial unique index per `(user_id, system_key)`). `chat_sessions.group_id` is nullable and uses `ON DELETE SET NULL`; deleting a group preserves conversations and media. Startup DDL adds the group FK/index, `system_key`, `user_configs.ungrouped_collapsed`, and runs a one-time idempotent migration moving ungrouped historical Agent sessions into the user's built-in `Agent` system group (`system_key='agent'`, collapsed by default) without touching sessions already organized into user groups. System groups cannot be renamed or deleted, render below ungrouped unless pinned, strip redundant `Agent · ` title prefixes in display, show collapsed running/pending-gate badges, and are never inherited by the top-level New Chat button. Group organisation does not update conversation activity timestamps.
- `ChatMessage`: user/assistant messages and generation parameters.
- `GeneratedImage`: generated image or video records despite the historical model name. Its nullable `seed` (BIGINT, idempotent startup DDL) records the seed each result actually used; edits, older results and seedless workflows store NULL.
- `ReferenceImage`: uploaded user reference media.
- `StyleProject`, `StyleTarget`, `StyleCandidate`: style transfer projects (reference groups and settings as JSON), the images to convert, and their candidates, which double as the queue. All three are new tables created by `create_all()`; FKs cascade from users and projects.
- Session configuration contains multi-reference images, optional start/end keyframes and workflow options. Legacy end-frame prompts, loop state, frame counts and frame rate remain as historical database fields only; current generation does not accept or restore them.
- Sessions and messages also persist width, height and original-size preference. Startup adds their nullable columns with idempotent DDL; missing historical sizes use workflow defaults in the frontend.
- The selected prompt preset is a JSON snapshot in `chat_sessions.config_prompt_preset` and `chat_messages.prompt_preset` (idempotent DDL); message `content` holds only the user's description.
- `chat_sessions.config_prompt_preset_choices` is a nullable JSON map of workflow IDs to preset snapshots; a missing key means uninitialized, and `null` means an explicit opt-out. Startup adds the column with idempotent DDL. Preserve this map through mode switches and session restore so defaults never undo a user's cancellation.
- `chat_sessions.config_input_drafts` is a nullable JSON map of `image` / `video` composer drafts: description, references, start/end frames, ordered motion images or motion video, motion-analysis snapshot and parked images. Image and video workflows (metadata `output_type`) keep independent composers. Switching between them stashes the live input and restores the other type's (empty the first time); switches within one type keep the existing carry/park behavior (`buildWorkflowTransition`, `utils/composerDrafts.ts`). The live type is mirrored too, so its parked images persist. Saves validate draft image ownership, media cleanup treats every draft image as referenced, and session deletion removes them. Startup adds the column with idempotent DDL.
- Startup calls `Base.metadata.create_all()` and applies explicit idempotent DDL for deployed schema additions such as `is_pinned`.
- Session input restoration tracks `composerSessionId` and `sessionConfigStatus`; only ready inputs owned by the current session may autosave. `SessionSaveQueue` debounces and serializes per session, flushes before a session read, and retains failed saves in memory for retry. Loading/error states disable the composer without saving blanks. `GET /api/chat/sessions/{id}/config` resolves missing legacy inputs read-only: saved scalar prompt (including explicit `''`), then active-type draft mirror, then latest owned user message in that input type. Keep explicit empty references and preset opt-outs; logout invalidates pending reads and queued saves.
- Alembic is installed but the repository has no `alembic.ini`, migration environment, or versions directory. `create_all()` does not alter existing columns. Any real deployed schema change requires an explicit migration strategy.
- Startup also runs the idempotent migration in `server/legacy_media.py`: media from the retired style-reference table is appended to its owned assistant round, preserving existing results, before that legacy table is dropped. Historical workflow IDs remain in messages; unavailable workflows cannot be regenerated directly.

## Configuration

- `.env` is the source of truth for application/server settings, ports, database/auth settings, model configuration, external APIs, and paths.
- `.env.example` is the complete variable manifest. Keep it synchronized with every Pydantic Settings alias in `utils/config_loader.py`.
- Every declared environment field must exist. Optional integrations are disabled by leaving their API key empty, not by omitting variables; required model and URL fields must remain non-empty.
- `AI_PROMPT_PROVIDER=codex` is the only supported LLM provider. All text/vision calls use the existing GPT Image proxy connection with `CODEX_LLM_MODEL=gpt-6-astra`. Image generation keeps its own model selection.
- Legacy prompt/title connection settings have been removed; `scripts/migrate_chatgpt_env.py` migrates existing `.env` files without displaying credentials.
- `configs/app_config.yaml` should contain only workflow file mappings, metadata, parameter definitions, and workflow defaults.
- Important config groups include app/server, ComfyUI, Qwen-Image-2.1, AI prompt, Codex LLM, GPT Image, video frames/background removal, image upscale, auth, database, Redis, and paths.
- Redis settings are reserved configuration only. Redis is not deployed, imported, or used by application runtime.
- Only the local/HTTP ComfyUI request implementation exists. `COMFYUI_CLOUD_*` and `COMFYUI_ENABLED` are currently placeholders rather than effective backend switches.
- Do not commit `.env` or hardcode credentials, host-specific secrets, API keys, or model credentials.

## Workflows

- Workflow metadata lives at `configs/app_config.yaml` under `workflow_defaults.workflow_metadata`.
- Public workflow IDs are `qwen_image_21_t2i`, `qwen_image_21_i2i`, `gpt_image`, `minimax_h3`, `minimax_h3_ref`, and `minimax_h3_face`. The default is `qwen_image_21_t2i`. `agy_image` is visible and callable only by the configured `AGY_IMAGE_OWNER_ID`.
- Image workflows support 1–16 results per request through count metadata; video workflows remain limited to one. Each ResultGrid image/video has a delete button in its media action overlay (no separate selection mode), using `DELETE /api/chat/sessions/{session_id}/messages/{message_id}/media`; retain the round and other results, preserve seed alignment, and unlink only unreferenced files.
- Z-Image (`t2i`) is retired from the application. Preserve its model/LoRA files, training data and outputs, and historical messages/media. Old sessions fall back to an available workflow without carrying over retired LoRAs; old messages cannot be regenerated directly.
- `qwen_image_21_t2i` / `qwen_image_21_i2i`: unified Qwen-Image-2.1 entry, separate native ComfyUI API graphs, up to three references in this app, optional compatible model-only LoRAs and RGBA PNG output. LoRAs are listed in `lora_models`; an entry may set `default_strength` (0.8 otherwise), used when a LoRA is first picked in an empty row, while switching an existing row to another LoRA keeps its strength. `Daikei` is the style-free v2 retrain (renamed from `DaikeiV2` on 2026-09-30, history migrated); the first version stays installed as `DaikeiV1.safetensors` but unlisted. Model filenames use `QWEN_IMAGE_21_*` settings. See `docs/qwen_image_21.md`; training uses AI Toolkit `arch: qwen_image_2`.
- `gpt_image`: OpenAI-compatible image generation/editing with optional multi-image input (up to 16 ordered reference slots via `reference_images`; legacy `reference_image/_2/_3` request fields are absorbed at the boundary). Message/session persistence dual-writes the `reference_images` JSON column and the legacy three columns, falling back to the latter for historical rows. Other multi-image workflows default to 3 slots; `max_reference_images` metadata sets the per-workflow cap.
- `agy_image`: optional personal Antigravity workflow for one image and up to three ordered references. The `agy-image` Compose profile runs the official CLI through ACP on a private Unix socket. OAuth state stays in the runner volume. See `docs/antigravity_image.md` for activation and login renewal.
- Wan (`flf2v` / `i2v`) is retired. Its application graphs, provider/request code, loop/frame controls, dedicated prompt analysis, installed weights and saved ComfyUI workflows are removed. Preserve historical messages/media and legacy database fields; old sessions use the common workflow fallback and old messages cannot be regenerated directly. Keep shared ComfyUI nodes and upstream code intact.
- `minimax_h3`: displayed as `MiniMax H3 · 首尾帧`; ComfyUI MiniMax H3 text/optional-keyframe video with optional native audio.
- All three H3 workflows share the `h3_audio` select (`silent` by default, or `native`). H3 always samples audio jointly, so silent mode removes the `h3_decode_audio` node and muxes video without a track. Frames are unchanged. Sessions and messages without the key, including old history, are silent.
- Seeds use the metadata parameter type `seed`: `qwen_fixed_seed` (both Qwen executions) and `h3_fixed_seed` (both H3 workflows); `''` means random. Providers registered with `seed_option` receive `ProviderInput.seed` from `round_seeds`: a fixed seed gives result n seed + n − 1 (so it must leave room for the batch below 2^53), while random mode draws a distinct 32-bit seed for every result. Seeds travel with `media_generated`, task snapshots and `generated_images.seed`; history and round APIs return `seeds` parallel to `images`, and `/chat/save` accepts `seeds` to keep them aligned. The frontend keys `mediaSeeds` by result URL, shows a reusable seed badge on each result, tags fixed-seed rounds, and resets seeds to random for new sessions. The retired `qwen_seed` key stays filtered.
- `minimax_h3_ref`: H3 Ref2VA uses one character image plus either 1–8 ordered pose images or one motion video directly as references. `motion_reference_images` is persisted in message/session JSON columns with idempotent startup DDL. Preserve image order and ownership in upload, history, regeneration and media cleanup. See `docs/minimax_h3_reference.md`.
- The motion video (metadata `supports_motion_reference_video`, `max_motion_reference_video_seconds`) is uploaded through `/api/media/upload-motion-video`, which sniffs the container, forces its demuxer, trims to the limit and stores silent 24 fps H.264 as `/uploads/reference/{uid}/{hex}.mp4`; only that exact form is accepted (`motion_reference_video`, Text columns via idempotent DDL, drafts included). The clip sets the output length (at least 4 s), the reference is conformed to the output frame count and downscaled to `MINIMAX_H3_TOKEN_BUDGET` (an estimate pending GPU calibration), and its soundtrack is never used. Analysis samples 8 frames under the `reference-video-*` policies.
- Ref2VA automatically analyzes the source scene and ordered poses through the existing Codex vision client before sampling. By default (`pose` mode) it preserves identity, background, lighting, camera, crop and source aspect ratio. `motion_prompt` stores the input-bound, editable analysis snapshot separately from the user's description. The generic provider enrichment stage runs inside the owned generation task; failed/cancelled analysis must never start video generation. Preview uses authenticated `/api/prompt/analyze-motion` with the same ownership checks.
- The current `video_fixed_camera` prompt preset declares `requires_motion_reference`: both UI and backend require a motion-capable workflow and ordered pose images. Reference images determine the actions, poses and order; user text only adds compatible timing, pauses or sound details. The motion-analysis policy identifier is included in backend/frontend input hashes to invalidate older analysis. Preserve saved preset snapshots; reselecting loads the latest preset.
- `video_reference_shot` (参考镜头动作) declares `motion_reference_mode: "shot"`: the subject image supplies only the character's or element's appearance, while camera, composition, poses, actions and scene follow the ordered references. `for_provider()` derives the non-persisted `GenerationParameters.motion_reference_mode`; snapshots without the field use `pose`. Shot mode switches the final prompt (`SHOT_REFERENCE_RULES` replaces `FIXED_SCENE_RULES`), the vision-analysis instructions, and the policy (`reference-shot-v1`, which keeps pose-mode hashes unchanged). It also makes the automatic canvas follow the first reference (`canvas_image_index=1`). `/api/prompt/analyze-motion` accepts `motion_reference_mode`, and the frontend mirrors the policy in `motionPromptSourceKey`.
- `minimax_h3_face` (displayed as `MiniMax H3 · 换人`) is whole-person replacement as its own generation method: it belongs to the `图生视频` category and is picked in the settings modal's 「生成方式」 dropdown next to the other two H3 methods (no `method_group`, so the three stay separate and each keeps its own stashed settings). It has no prompt preset and no `default_prompt_preset_id`. The mode is the workflow's own: metadata `motion_reference_mode: "shot"` is exposed by `WorkflowCatalog.describe()` and the registry binds `MiniMaxH3ReferenceProvider(comfyui, default_mode="shot")`, whose `resolve_mode()` lets the workflow's mode win over the preset-derived one, so it uses `SHOT_REFERENCE_RULES` / `SHOT_VIDEO_RULES` and the `reference-shot-v1` / `reference-video-shot-v1` policies with the canvas following the first reference. Its graph is `minimax_h3_face_workflow_api.json` (no longer shared with `minimax_h3_ref`): before Ref2VA it runs a SAM3 branch — `CheckpointLoaderSimple` (`sam3.1_multiplex_fp16.safetensors`, 1.7 GB in `models/checkpoints/`, required on the ComfyUI host), `CLIPTextEncode` (`person`), `SAM3_Detect`, `ImageInvert`, `ImageCompositeMasked` and `ImageScaleToTotalPixels` (0.15 MP) — then feeds the highlighted clip to `ref_videos.ref_video_0`. Those nodes carry `h3_sam3_*` titles; `local_comfyui_request` deletes them together with the video nodes when no motion video is attached, so the pose-image path is unchanged and the removal is a no-op on graphs without them. It replaced the retired `video_reference_face` preset; snapshots saved in older sessions still work as stored. Measured 2026-10-16 on one public clip: the masked reference produced a delayed replacement (original performer for the first ~2 s), so it is adopted by product decision rather than by measurement.
- Current video presets declare `workflow_ids`: `video_motion` / `video_transition` only target `minimax_h3`, and `video_fixed_camera` / `video_reference_shot` only target `minimax_h3_ref`. The preset menu hides incompatible entries. Metadata `default_prompt_preset_id` selects `video_transition` for the frame mode and `video_fixed_camera` for the reference mode on first use; the input remains supplementary text. Old snapshots without scope keep their original capability validation for regeneration.
- Image workflows have no default preset (since 2026-09-29): first use starts with an empty description and no preset, and presets are chosen from the plus menu. Sessions that already recorded one, including the former `sketch_finish` default, keep it until the user removes it. Qwen's text/edit executions share manual preset choices and opt-outs across reference upload/removal; both workflow keys remain in the persisted map. GPT Image keeps its own choice. Preserve existing descriptions, snapshots and explicit cancellations.
- `pose_composition` (仅参考姿势构图) is an image preset that takes only pose, action, composition, camera angle and aspect ratio from reference 1. Appearance, clothing, colors and background come from the description, and rendering comes from the selected LoRA. Like `sketch_finish`, its prompt must contain no style terms (enforced in `tests/test_llm.py`).
- `workflow_files` also contains internal `image_upscale` and `image_upscale_invsr` workflows. They are utility workflows, not selectable generation modes.
- Current JSON files are `qwen_image_21_t2i_workflow_api.json`, `qwen_image_21_i2i_workflow_api.json`, `minimax_h3_workflow_api.json`, `minimax_h3_ref_workflow_api.json`, `minimax_h3_face_workflow_api.json` (Ref2VA plus the SAM3 branch), `image_upscale_workflow_api.json`, and `image_upscale_invsr_workflow_api.json`.
- Common metadata fields include `label`, `description`, `category`, `method`, `motion_reference_mode` (a workflow's inherent reference mode), input capability flags, `output_type`, `prompt_template`, and `parameters`.

## Adding A Workflow

- For a ComfyUI generation workflow, add the exported API JSON, register `workflow_files`, add `workflow_metadata`, and verify whether generic service dispatch supports its inputs and outputs.
- For an external API workflow, add environment-backed configuration, a provider adapter/registry entry and metadata with `provider`, plus request fields/types if needed. Do not add a dummy ComfyUI JSON or platform branches to the coordinator.
- For an internal utility workflow, add only the `workflow_files` mapping and consuming backend logic unless it should be selectable by users.
- Workflow discovery, provider resolution, validation and max_count share `WorkflowCatalog`; every selectable workflow must declare a registered `provider`. Audit specialized UI input behavior in `ChatInput.tsx` and `SettingsModal.tsx` when adding capabilities.

## Frontend Architecture

- `frontend/src/main.tsx`: React entry point and `ErrorBoundary` installation.
- `frontend/src/App.tsx`: authenticated application shell and theme/layout.
- `frontend/src/features/generation/`: generation store slice, event handling and connection hook. Use the slice actions for task transitions and result refreshes; preserve revision guards against stale responses.
- `frontend/src/stores/appStore.ts`: primary Zustand state and most current store types.
- `frontend/src/features/sessionGroups/`: account-scoped group navigation and serialised metadata writes. Refresh sessions, groups and ungrouped collapse state through `refreshSessionNavigation` without switching the composer; pending creates/deletes and revision guards prevent stale reads, and logout invalidates pending work. The sidebar supports group menus and desktop drag-to-group; sessions pin within their group, and top-level new conversations inherit the current conversation's group.
- `frontend/src/features/style/`: the 风格迁移 full-screen tool (sidebar button, `?style=<project_id>`), opened like Live2D Studio; only one of the two overlays is open at a time. Pure rules (which result to export, filters, estimates, `report.csv`) live in `logic.ts` and are tested in `frontend/tests/styleTransfer.test.ts`.
- `frontend/src/api/client.ts`: Axios setup, JWT injection, and mixed error-envelope handling.
- `frontend/src/api/services.ts`: REST methods for auth, sessions, generation, media utilities, and persistence.
- `frontend/src/api/websocket.ts`: authenticated WebSocket connection, browser connection ID, and reconnect handling.
- `frontend/src/types/api.ts` and `frontend/src/types/models.ts`: API and persisted model types.
- `frontend/src/types/store.ts` re-exports the active store type. Chat message types live in `types/models.ts`; transport types live in `types/api.ts`.
- `frontend/src/components/FrameExtractionModal.tsx`: frame extraction, workset selection, edits, background processing, upscaling, and export flow.
- `frontend/src/components/ResultGrid.tsx`: generated media display and entry points to media tools. Sending a round (`addChatMessage` increments `scrollToLatestRequest`) always scrolls to the bottom, even after the user scrolled up; new results only follow when the view is near the bottom. The list stays pinned to the bottom when the composer grows. Session switches restore the saved position.
- `frontend/src/components/RoundNavigator.tsx`: one tick per round beside the result scrollbar, vertically centered and compact (8px per round, at most 40% of the result area or 320px; ticks compress beyond that); hover previews, click jumps, touch taps pin the preview first. Unloaded earlier rounds come from the session outline, and jumping loads pages until the round renders. The rail ignores pointer events so wheel and touch scrolling stay native; hits are resolved by coordinates on `.results-area`. Jumps and sends bump ResultGrid's navigation token, which cancels queued follow-to-bottom scrolls and pending session-position restores.
- `frontend/src/components/ChatInput.tsx`: the composer. On phones (≤600px) its toolbar stays on one row: 参考图/姿势图 are icon-only, the workflow select shows only the category name (only its icon below 380px), and the tools scroll horizontally instead of wrapping. Check the width budget before adding toolbar buttons. Ant Design `autoSize` does not re-measure when a placeholder changes, so textareas with dynamic placeholders pass `autoSize` through `utils/placeholderAutoSize.ts`.
- `frontend/src/components/PromptExpansionModal.tsx`: 扩写助手, text expansion only in every workflow; keeps result editing, copying, applying and image-mention validation. Preset selection and the preset tag's change action use the input's plus menu. Motion analysis stays in the existing plus action and generation pipeline. An applicable selected preset is sent only as read-only `preset_prompt` context (a system message with image mentions as plain text); expansion rewrites only the user's description and never restates the preset, which generation still prepends once. The `minimax_h3_ref` template likewise leaves fixed-scene rules and reference actions to the server. A draft per session and input type (image/video: original description plus last result, `utils/promptExpansionDrafts.ts`, localStorage, latest 60 drafts, cleared on logout; an older session-only draft is handed to the other type on the first write) survives applying, closing and reloading. It starts only after the user expands, edits or imports text. A saved original is never replaced by the input automatically; "用输入框内容覆盖" does it manually, and the input only prefills when that session and type have no draft.
- `frontend/src/components/BackgroundOptionsFields.tsx`: shared background-removal controls.
- `frontend/src/utils/frameColorReplacement.ts` and `imageUpscale.ts`: client-side frame/color and upscale helpers.
- Preserve the existing Ant Design and product-specific interaction patterns unless the task explicitly requests a redesign.
- The current Vite development proxy targets `localhost:8000`, while `.env.example` defaults `SERVER_PORT` to `14600`. Align one side before local integrated testing.

## WebSocket Behavior

- `server/websocket/manager.py` owns user-scoped connection delivery; `routes.py` owns authenticated routes and the application event subscription.
- Connections require `/ws?token=<JWT>`; unauthenticated connections close with code `1008`.
- After connecting, the frontend sends an `init` message with a browser connection ID from local storage. This is not a database chat-session ID.
- The lifespan installs an event subscriber that sends immutable `StateEvent` payloads through `manager.publish()`. Private task messages only reach the owning user's authenticated connections.
- State messages use `{"type":"state_change","field":"is_generating","value":true}`.
- Generation errors use `{"type":"state_change","field":"error","value":"..."}`, not a top-level WebSocket `error` message.
- Useful log markers include `[WebSocket] 客户端已连接` and `[WebSocket] 会话ID已设置`.

## ComfyUI And API Integrations

- `comfyui/comfyui_service.py`: stateless cached workflow templates (deep-copied per sample) and optional `ComfyUINodePool` dispatch.
- `comfyui/node_pool.py`: multi-node ComfyUI scheduler (`COMFYUI_EXTRA_NODES`), `gpu-broker` telemetry/avoidance, failover cooldown, persisted node toggles (`uploads/.system/comfyui_nodes.json`), and per-task cancellation routing.
- `tools/gpu_broker/broker.py`, `scripts/gpu4090.py`, `scripts/sync_comfyui_models_to_4090.py`: host-side GPU coordinator for shared LAN 4090 (`nekocon-4090`, ports 8188/18189), exclusive leases with automatic ComfyUI `/free` VRAM release, and resumable gigabit model sync. See `docs/remote_gpu_node.md`.
- `comfyui/requests/comfyui_request_interface.py`: request abstraction.
- `comfyui/requests/local_comfyui_request.py`: active HTTP ComfyUI implementation.
- Preserve existing UTF-8/GBK compatibility when touching temporary workflow files.
- In remote Docker, `COMFYUI_HOST=comfyui` works only if that hostname is reachable from `ai-draw-network`; this Compose file does not create a ComfyUI service.
- `utils/openai_image.py`: OpenAI-compatible image generation/editing.
- `utils/llm.py`: shared Codex text/vision client for prompts, titles, analysis and training captions.
- `utils/pixel_lab.py`: latent PixelLab integration, currently absent from selectable metadata.
- `utils/ai_prompt.py`: OpenAI-compatible prompt expansion.
- `utils/session_title.py`: automatic chat title generation.

## Media Processing And Storage

- `server/image_upscale_methods.py` registers Lanczos, APISR, Real-CUGAN, Real-ESRGAN, and InvSR capabilities.
- `utils/video_frames.py` implements probing, extraction, normalization, background removal, spritesheet/GIF/APNG construction, and ZIP export.
- `utils/media_processor.py` contains image/video resize and ffmpeg-backed helpers.
- `utils/image_reference.py` normalizes reference-image input and dimensions.
- `utils/thread_runner.py` provides a singleton event-loop thread for async work that must not block the FastAPI loop.
- `utils/file_storage.py` owns upload/generated media paths.
- `uploads/` is shared with Caddy and exposed under `/uploads` without per-request authorization.
- The `huggingface-cache` volume persists downloaded model weights across deployments.

## Live2D Studio

- Turns a character picture into a raster mesh-rig character and edits its parts, parameters and motion; see `docs/live2d_studio.md` and the data format in `docs/live2d_format.md` (both Chinese). Entry points: the sidebar button, `Live2D` on chat images, and `?live2d=<project_id or job_id>`. Output is not official Live2D (`.moc3`).
- One engine file, `frontend/src/features/live2d/engine/engine.js`: a plain script that sets `globalThis.MeshPlayer`. The Studio, exported pages and AI build jobs all use it, so keep it free of module syntax and dependencies. Old data must keep rendering pixel-identically. Without WebGL2 it falls back to a software rasterizer that shares the deformation code.
- `server/live2d/schema.py` validates projects with the standard library only, because it also runs on the host outside the backend image (`python3 server/live2d/schema.py <folder>`).
- `server/api/live2d.py` (`/api/live2d`, authenticated, owner-only) reads and writes `live2d_projects` (created by `create_all()`): `document` is the current state, `original` the imported one. Saves carry `revision` and return 409 on conflicts.
- Project files live in `uploads/live2d/{uid}/{project_id}/`, textures named by content hash. `live2d` is deliberately not in `USER_SCOPED_ROOTS`, so chat media cleanup never touches project files; `server/live2d/store.py` owns their cleanup.
- Slider changes are temporary `overrides` until the user adds a keyframe. Canvas posing (`rigDrag.ts`) needs `handles` in the character data. PSD round trips match layers by the `[part id]` suffix in the layer name.
- The playhead (`clock.ts`) changes every frame and stays out of React state; sliders and the timeline subscribe and write to the DOM. Edits go through `edit()` in `store.ts` and must reuse unchanged references, because the engine compares references to decide what to rebuild.
- Exports: the browser renders the frames with a second player and uploads them in batches (`/projects/{id}/renders`, `server/live2d/export.py`); PNG, PSD and the web bundle are made entirely in the browser.
- Automatic creation uses `live2d_jobs` (created by `create_all()`; states in `server/live2d/jobs.py`, routes in `server/api/live2d_jobs.py`): the backend plans with the Codex vision client, the user reviews the plan and the layers, and the host worker splits, redraws and builds. Job pictures live in `uploads/live2d/{uid}/{job_id}/`. Changes are pushed as the private `live2d_job` event with a summary only. These routes are async: never hold a job row lock across an `await`, or the worker's progress requests block the event loop and freeze the whole backend (SQLite tests cannot show this; `test_files_are_handled_without_holding_the_job_row` guards it).
- The host worker `tools/live2d_worker/` (systemd unit `live2d-worker`, data in `/opt/live2d-worker`) claims jobs with the `aidraw` CLI's token, so only that account gets automatic creation (`enabled` in `GET /api/live2d/jobs`). It is not in the Docker image, and a web deployment does not update it: rerun `install.sh` after changing it, the engine, the schema or the format document.
- AI runs are isolated: a Codex permission profile or bwrap limits files to the job folder plus the tools, and a systemd scope blocks local and LAN addresses. Never hand the AI credentials or wider paths. Known gap: agy needs its login to run, so `~/.gemini` is mounted in its sandbox and its commands can read the login and other Antigravity conversations (Codex commands cannot read theirs). Results are re-checked with the worker's own copy of the kit, not the copy the AI could change.
- After the AI hands in, `critic.py` has a separate, fresh conversation compare zoomed frames with the source and list flaws by second and coordinate; the list goes back to the building conversation for at most two repair rounds (`polish` in `build.py`). A repair that fails more checks is taken back, and a failed look never blocks delivery. Passing `kit/check.py` does not prove that the motion is clean.
- Plans may contain `poses`: pictures that change only one arm and hand, aligned with the source, so the AI cuts raised hands from them instead of inventing them. Plans saved earlier lack the key.
- Slider ranges have targets in `brief.md` (head turn ±20°, up/down and tilt ±15°; free arms are `armL` / `armR` with shoulder 60° out / 30° in, elbow 45°, wrist ±30°), checked by `RANGES` in `kit/check.py`. The editor can change a slider's range (`RangeDialog.tsx`, one undo step); ranges wider than `original` are marked as unverified. The engine never reads ranges.
- Characters run in Phaser 4 games through `tools/live2d_runtime/live2d.ts` (loader type `live2d`, `this.add.live2d`, crossfades, action `events`, `character.expressions`, talk, auto blink, look-at, anchors, picking). `aidraw live2d export` (`tools/aidraw/aidraw_cli/live2d.py`) writes `<key>.json` + atlas + thumbnail into `public/`, vendors the runtime and engine into `src/vendor/live2d/`, and registers the asset pack and `art/spec.json`; `skills/aidraw/references/live2d.md` is the agent guide. phaser-studio (`/opt/phaser-studio`) recognizes `live2d` entries and its game template ships the runtime plus an `actors` list; refresh the template's `src/vendor/live2d/` when the runtime or engine changes. The engine caches springs per action (`prepare`) and blends channels and spring offsets during `setAction(next, { fade })`; one-shot actions (`loop: false`) simulate from rest without wrapping.
- A finished Astra build can be revised from the web (`POST /api/live2d/jobs/{id}/revise`, done page and project menu): the request lives in `options.revise` until the run ends, the worker resumes the same Codex conversation (`continued()` in `build.py`, once per request id) and delivers a new project. Changed materials or a swept job folder fail instead of rebuilding. The worker keeps job folders and conversation logs 30 days (`KEEP_DAYS`, same as `DONE_DAYS`).
- The timeline edits actions: new empty actions, settings (label, game id, duration, fps, loop; `retime` stretches keys, eases, events and effects or keeps their times), an event track (`events`), per-key `ease` (`in`/`out`/`both`: zero tangent on that side; unmarked data renders as before), and a dope sheet aligned with the ruler (`DopeSheet.tsx`, column moves). Keyframe edits keep `ease` marks in step (`timeline.ts`).
- The AI can add one action to a finished project (job `kind` `action`, `POST /api/live2d/projects/{id}/actions`): `planner.make_action_plan` writes a storyboard from the picture and the current sliders, optional pose pictures go through the split stage, then `tools/live2d_worker/action.py` builds on a copy of the project with `brief_action.md`. Only additions are allowed (a guard compares every round with `base/`; the one change allowed on an existing part is a new `opacity` switch driven by a new slider and fully shown at 0), `kit/check.py --action <id> --controls <new>` checks just that action, and the worker posts a package to `POST /worker/jobs/{id}/action`. `server/live2d/additions.py` merges it into the project's latest revision (new ids only, wider ranges, union stage; never across an `await` while the rows are locked), and an open Studio absorbs it with the same rules (`absorb.ts`) and adopts the new revision.
- Side-scroller characters are built from a right-facing profile picture (job option `view: "side"`, `planner.SIDE_NOTE`): near/far limbs are separate layers, `character.facing` is `right`, legs use IK with foot targets driven by `footN` / `footF`, arms are `armN` / `armF`. `brief.md` keeps `<!--side-->` / `<!--front-->` blocks that `build.for_view` picks from, and `kit/check.py --view side` measures ranges against leg length. Walk and run are in-place loops whose `travel` (source pixels per loop) the game turns into speed (`speedOf()` in the runtime, `face()` flips by the drawn facing); `check.py` checks each shoe separately against `travel / duration`, sampling exact cycle endpoints even for 15 frames at 24 fps. The export anchors the character at the lowest opaque shoe edge, and the Studio's action settings expose `travel` for side loops. Jumps are one-shot with `takeoff` / `land` events and the game supplies the height.

- Combined Live2D projects use `live2d_view_sets` (created via `create_all`) to group two new owned project snapshots. The front ID is canonical, `live2dView=side` selects the side. Preserve per-view files, revisions, history, source and action jobs. Shared name and view settings affect both revisions. The browser ZIP contains the side under `views/side/`. Phaser v3 runtime loads both rigs from one atlas, supports `face("front")`, `setView` and automatic selection by action, and preserves the last sideways direction. See `docs/live2d_studio.md`.

## Style Transfer

- 风格迁移 converts many old-style images (for example Spine slices) to a new style from 「旧画风 → 新画风」 example pairs, keeping shape and position. It is open to every logged-in account and has no daily cap: the run dialog shows the number of GPT Image calls and an estimate before anything is queued. Details in `docs/style_transfer.md` (Chinese).
- Only GPT Image is used (`utils/openai_image.py`, called with `max_retries=0` so the runner owns retries). The zero-shot comparison on 2026-12-15 (baseline 1, `/opt/mmg-style-test/`) found Qwen-Image-2.1 edit unusable for this and agy slower with weaker texture.
- Files live in `uploads/style/{uid}/{project_id}/` (`refs/`, `targets/`, `cands/`, `manual/`), named by content hash. `style` is deliberately not in `USER_SCOPED_ROOTS`; `server/style/store.py` owns cleanup and deleting a project removes the folder.
- Reference groups are JSON on the project. Uploading an old/new pair splits both images into objects by connected component (`server/style/imaging.py`), pairs them by position and registers scale and offset; pairs whose overlap is below 0.88 (likely redesigned) start disabled. Each request carries the target plus at most three enabled pairs of its group; `server/style/prompt.py` holds the prompt (`VERSION` is recorded on every candidate).
- Every image is placed on a 1024 white canvas at the group's scale, chosen so old lines are about 8.6 px wide (the 1.25× of baseline 1); examples use the same scale and are cropped to their densest window when too big. Results are moved back if the model shifted the whole picture by 0.5–8 px and cropped back to the original size; that model picture is kept as `request.raw` (`cands/*_raw-*.png`).
- The delivered file is recomposed from it (`server/style/compose.py`, after the 2026-12-17 feedback about fringes, heavy texture and colours drifting per image): only the model's lines near the original black lines are kept and shifted to the examples' line colour; alpha is the original's exactly; fills follow the original's flat colour regions; rim lines are forced and lines the model missed are restored from the original. Fill colours (`colors`) are decided per original colour (colours within ΔE 3 grouped, since one visible colour is often several values one apart): `examples` (default; user decision 2026-12-17, "colours should follow the reference changes as far as possible") maps colours the references contain through an old → new palette learned from all the group's example pairs (area vote, redesigned areas dropped; unchanged colours count, so brown stays brown), and gives colours the references lack the median colour the model painted for them in that slice, blending by `Palette.trust`; near-white is kept; `model` uses the model's colour for everything (flat, model line pixels excluded, translucent parts un-composited from the white canvas), so colours differ between slices; `original` keeps them. Project `settings.post` (`mode` compose/raw, `colors`, `texture` 0–1, `restore`) controls it.
- Each candidate records `request.post` (settings, example fingerprint, `compose.VERSION`). A second loop in the runner reprocesses done candidates whose record differs from the project's (settings or examples changed, or `VERSION` bumped) without calling GPT; errors are recorded and not retried for the same settings. Candidates from before 2026-12-17 use their old file as the raw picture. `counts.refining` reports the backlog.
- Each candidate is measured against the input (overlap, line offset, kept lines, new lines along cut edges, paint outside the slice, line colour versus the examples). In compose mode only offset and size flags remain, plus a flag when over 15% of the lines were restored; raw mode keeps all flags. The auto pick prefers unflagged candidates with the smallest offset. Export priority is manual fix > user pick > auto pick, built in the browser with the Live2D `zipStore`.
- Queue rules (`server/style/runner.py`): connection failures requeue without counting and pause the whole queue after three in a row (2–10 min); 5xx and broken images retry three times (30 s, 2 min, 5 min); 429 pauses 5 minutes; other 4xx fail at once. Progress is the private `style_job` event; a stop cancels queued rows and lets running calls finish. A deploy restarts the backend and repeats any running call, so check `style_candidates` for `running` rows before deploying.
- Group and settings changes are small operations applied to the latest JSON under a row lock (`populate_existing()`), never across an `await`; image work runs in threads.

## Agent Bridge

- Lets command-line agents drive ai-draw under the user's own account; see `docs/agent_bridge.md` (Chinese). Everything is additive: new tables are created by `create_all()`, no new settings.
- Auth: personal access tokens (`aidp_` prefix) in `agent_access_tokens` store only the sha256, expire (90 days by default), can be revoked and record `last_used_at` at most every 10 minutes. `server/auth.py:get_user_from_token` accepts them, so every HTTP route and `/ws?token=` work with a PAT. Tokens are minted only inside the backend container: `docker exec -i ai-draw-backend python -B -m server.agent_bridge.tokens create|list|revoke|users`.
- Router `server/api/agent.py` (`/api/agent`, authenticated): `me`, `slot` (another user's task shows only `busy`), `tasks/{task_id}` (per-task snapshot from `TaskManager.task()`, kept 24 h per owner), `sessions` (UI defaults but `config_prompt=''`, so agent prompts never prefill the composer), `uploads`, `rounds`, and review gates. Routes that publish events are `async` so the event subscriber runs on the event loop.
- Uploads (`server/agent_bridge/uploads.py`) are stored byte-for-byte (PNG/JPEG/WebP/GIF incl. animation and alpha, MP4/WebM probed with the motion-video helpers) under `/uploads/agent/{uid}/{YYYYMM}/{hex}.{ext}`; `agent` is in `USER_SCOPED_ROOTS`, so they are owned references and are cleaned with the usual unreferenced-media rules. Unreferenced files older than 7 days are swept on the user's next upload. Do not reuse `reference/` for them: its motion-video pattern and sweep would collide.
- Posted rounds are a user message with `workflow=NULL` plus an assistant reply whose `generated_images` point at owned media; they render like results but cannot be regenerated.
- Review gates (`review_gates`, `server/agent_bridge/gates.py`): at most one open gate per session (creation locks the session row; `replace_open` cancels the old one). Picks must resolve to `generated_images` of that session for that user, including rounds the user generated by hand; they are re-resolved on submit. `max_picks=0` is a confirm-only gate. Decisions are `approve` / `redo`. The FK to `chat_sessions.session_id` is `ON DELETE CASCADE`; the ORM model of sessions does not declare the relationship.
- Events: `agent_gate` (full gate payload) and `agent_session` (`session_created` / `round_posted`) are private user events. The frontend (`frontend/src/features/agent/`) keeps open gates in a separate store, shows `ReviewGateBar` above the composer and `GatePickToggle` on results, syncs the visible session's newest 50 messages when an agent posts, follows same-account tasks started elsewhere while the tab is idle (`features/generation/events.ts`), and opens `?session=<id>` links after login.
- CLI `tools/aidraw/` (host Python 3.12, requests + Pillow; wrapper `/usr/local/bin/aidraw` via `tools/aidraw/install.sh`) and the shared agent skill `skills/aidraw/` (symlinked from `~/.agents/skills/aidraw` and `~/.claude/skills/aidraw`). Keep the CLI, skill references and these endpoints in sync. Neither is copied into the Docker image.
- Agent workflow (user decisions; details in `docs/agent_bridge.md` and `skills/aidraw/SKILL.md`):
  - The user picks and edits in the web UI. Open the gate the moment a result lands (`aidraw gen|video --gate "…"`), and chain "wait for the pick → post-process → write into the project → self-check → post the processed asset → post-delivery gate" into one background command, so nothing waits on an agent turn.
  - Self-review reports technical defects and aesthetic concerns; it does not cancel a pending user choice or hide shown candidates over subjective proportions/style. An explicit user-selected image, including one from an old cancelled gate, becomes the visual baseline. See `skills/aidraw/references/review-gates.md` for cancellation and recording an old-image choice.
  - Sessions hold only generations, the user's own edits, and the agent's processed assets (cutouts, sprite-sheet animations) with their description in the same post. No text-only posts (corrections, status), in-game screenshots, `mock` previews, comparison sheets or check results: those go to the agent's chat. `aidraw post` requires media; `aidraw round delete` removes only rounds the job log records as the agent's posts.
  - Post-delivery gate (`--min 0 --max 1`): submit without a pick = accepted; pick the user's edit (编辑帧 export, 编辑 image) = deliver that edit; redo = regenerate. `aidraw round list --job … --user-only` finds edits made outside a gate (media not in the job log's `gen`/`post` records).
  - Gates leave a conversation in the session (rounds with `workflow` = `agent_gate`, details in `workflow_options`):
    - Opening a gate adds the agent's question (assistant side; `{agent_gate: "question", gate_id, min_picks, max_picks, status}`). Its status becomes `submitted`, or `cancelled` with the reason.
    - Submitting adds the user's answer (user side; `content` from `gates.answer_text`, picks in `reference_images`).
    - `POST /api/agent/gates/{id}/ack` sets the answer's `acknowledged_at`. `aidraw gate wait` and `gate submit` call it, so the UI shows 「Agent 已收到」 or 「等待 Agent 读取」.
    - Agents must wait on gates with jobs that wake them (Claude Code `run_in_background`). A detached waiter left a redo unanswered on 2026-10-13.
  - Agent posts use `workflow` = `agent_post`; their text shows on the assistant side with the media. Posts from before this change (user message without `workflow`) are treated the same in `frontend/src/features/agent/bubbles.ts`.
  - Both agent workflows (`gates.AGENT_WORKFLOWS`) get `params` on assistant messages in `/api/chat/history` and the rounds API. They are skipped when the composer is restored from history.
  - Video: `aidraw video` drives MiniMax H3. Looping sprite animations use only `--first` with `video_motion`; omit `--last` and `--loop` so the model keeps moving instead of settling early into an end pose. Use `video_transition` and an end reference only for an explicitly requested two-endpoint transition. A clip takes about 15 minutes. Choose a complete loop from the video before conversion; `skills/aidraw/scripts/video_to_sheet.py` matches the static sprite (`--match`: scale, feet row, centre line; frames grow upwards with headroom when the motion rises above it), trims still holds at both ends, caches cutouts by frame content, packs without blank cells when the count allows, and registers it (asset pack with `endFrame`, `art/spec.json`, job log). Trimming alone does not guarantee a seamless loop. `edit_to_sheet.py` does the same for the user's 编辑帧 export and keeps the user's frames as they are.
  - 编辑帧 exports carry an `ai-draw` record (`utils/video_frames.export_record`; PNG iTXt for sprite sheets, `meta.json` in ZIPs): frames, grid, frame size, plus the `meta` the frontend sends (source video, source fps, extraction and preview fps, range, per-frame source time and size). Frame extraction (`extract_frame_items`) decodes the range at the clip's own rate and picks by frame number; ffmpeg's `fps` filter repeated and dropped frames.
  - Cutouts use only the backend's 背景处理 algorithms, never colour keying (`edge`, 换色). Keying from the border leaves background in enclosed gaps, such as the gap between an arm and the body.
    - `tools/aidraw/aidraw_cli/cutout.py` mirrors the 13 choices and defaults of `frontend/src/components/BackgroundOptionsFields.tsx`; keep the two in sync.
    - `skills/aidraw/scripts/cutout_compare.py` runs every variant (`aidraw rmbg --all`). The agent picks from the comparison sheet and reports the choice in its chat (the sheet stays local), and the user can override with “用 #几”.
    - Local files are sent as PNG data URLs, so no copy is left under `/uploads/agent`.
- Background removal runs on the backend's CPU (the container has no GPU), and `utils/video_frames.py` keeps every model it has loaded in memory, about 6 GB for all 13. First use downloads the weights:
  - Hugging Face models persist in the `huggingface-cache` volume. rembg (`/root/.u2net`) and InSPyReNet (`/root/.transparent-background`) weights do not survive a container rebuild.
  - A stalled download (a 0-byte `.incomplete` blob; seen for BiRefNet `dynamic` and `matting` on 2026-10-12) blocks that request until the CLI's 900 s read timeout. `--all` then records that variant as failed and goes on with the rest.
  - BiRefNet loads are serialized (`_birefnet_load_lock`) and inputs are cast to the model's dtype: on 2026-10-13 two overlapping loads left torch's default dtype at fp16, and every BiRefNet request failed with "Input type (c10::Half) and bias type (float)" until the backend restarted.

## Verification

- Backend tests: `python -B -m unittest discover -s tests -p "test_*.py"`.
- Frontend tests: `npm --prefix frontend test`.
- Frontend lint: `npm --prefix frontend run lint`.
- Frontend production build: `npm --prefix frontend run build`.
- `npm run build` executes `tsc -b && vite build`.
- Docker is the final deployable build path; the Dockerfile builds the frontend but does not run backend or frontend unit tests.
- There is currently no CI workflow, backend formatter, backend linter, or backend type-check configuration.
- Report pre-existing lint/test failures accurately; do not fix unrelated backlog unless requested.
- Backend tests in the deploy image (tests are not copied into it): `docker run --rm --network none -v /opt/ai-draw:/src -w /src -e PYTHONDONTWRITEBYTECODE=1 ai-draw-ai-draw-backend:latest python -B -m unittest discover -s tests -p "test_*.py"`.
- Live2D worker (needs its own venv, see `install.sh`): `/opt/live2d-worker/venv/bin/python -B -m unittest discover -s tools/live2d_worker/tests`.
- Agent CLI and skill scripts (host Python): `python3 -B -m unittest discover -s tools/aidraw/tests` and `python3 -B -m unittest discover -s skills/aidraw/scripts/tests`.

## Common Change Guides

- API endpoint: edit the relevant `server/api/` module, add shared schemas to `server/schemas.py`, apply auth dependencies, update frontend services/types, and register only genuinely new routers in `server/api/__init__.py`.
- Generation behavior: edit the relevant module under `server/generation/`; preserve ownership, lifecycle, preview/result, error, cancellation and persistence semantics. Do not reintroduce task fields or background business logic into HTTP/WebSocket routes.
- Database model: edit `server/models.py`, define how existing deployed databases migrate, and do not assume `create_all()` changes existing tables.
- Workflow UI: update metadata first, then audit hardcoded workflow-specific branches and persisted session configuration.
- WebSocket: inspect browser Network/WS frames and backend connection logs; verify authentication and cross-client behavior.
- Frame processing: keep backend request models, frontend staged state, undo/redo, progress polling, and export cleanup consistent.

## Key Files

- `.env.example`: complete environment variable manifest.
- `.vscode/tasks.json`: deploy, status, logs, and restart tasks (all via `DOCKER_HOST=ssh://nekocon-server`).
- `Dockerfile`: Node/Python multi-stage application image.
- `docker-compose.yml`: FastAPI/PostgreSQL/Caddy composition and persistent volumes.
- `caddy/Caddyfile`: HTTP routing, uploads, API, and WebSocket proxy behavior.
- `configs/app_config.yaml`: workflow mappings, metadata, and defaults.
- `configs/workflows/`: ComfyUI API JSON files.
- `server/main.py`: app lifecycle and router mounting.
- `server/ai_draw_service.py`: application composition and utility facade.
- `server/generation/`: generation orchestration and adapters.
- `server/api/`: REST routers.
- `server/models.py`: ORM models.
- `server/database.py`: engine, sessions, startup table creation, and idempotent DDL.
- `server/auth.py`: JWT authentication.
- `server/websocket/routes.py` and `manager.py`: WebSocket authentication and scoped event delivery.
- `utils/config_loader.py`: environment-backed configuration.
- `frontend/package.json`: frontend scripts and dependency versions.
- `frontend/vite.config.ts`: dev server and proxy ports.
- `frontend/src/App.tsx`: application shell.
- `frontend/src/stores/appStore.ts`: primary frontend state.
- `frontend/src/api/`: frontend REST and WebSocket clients.
- `frontend/src/components/`: chat, result, settings, and media-workbench UI.
- `tests/` and `frontend/tests/`: current unit tests.
- `server/agent_bridge/`, `server/api/agent.py`, `frontend/src/features/agent/`: agent bridge (tokens, uploads, posted rounds, review gates).
- `tools/aidraw/` and `skills/aidraw/`: the `aidraw` CLI and the agent skill that uses it.
- `server/live2d/`, `server/api/live2d*.py`, `frontend/src/features/live2d/`, `tools/live2d_worker/`: Live2D Studio and its host worker.
- `server/style/`, `server/api/style.py`, `frontend/src/features/style/`: style transfer (风格迁移).
