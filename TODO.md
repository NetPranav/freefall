# Hey (Freefall Fork) — Feature Roadmap & TODO

Public repository: `NetPranav/freefall` (forked from `walidboulanouar/freefall`)
macOS application name: **Hey** (`Hey.app`)

## Side-by-Side Workflow

1. **Stable baseline**: The verified working build lives on the `stable` branch and as a runnable copy in `../stable/Hey.app`.
2. **One item at a time**: Implement each TODO item below on `main` (dev builds in `app/build/Hey.app`).
3. **Verify alongside stable**: Test the new feature side by side against `../stable/Hey.app` and run `make test` (all Python + Swift tests).
4. **Promote**: Once verified, push `main` to `origin`, fast-forward `stable` to `main` (`git branch -f stable main && git push origin stable`), and refresh `../stable/Hey.app`.

---

## Backlog (Build 1 by 1)

- [x] **1. Saved Routines UI, Persistence, CLI/MCP & Parameterized Variables**
  - Surface the existing AX-based routine recorder/replayer (`src/freefall/tasks/routines.py`, `src/freefall/server/routines.py`, `Protocol.swift` `RoutinePlan`) in `Hey.app` (save from completed tasks, edit/delete, bind to voice phrases or hotkeys).
  - Add CLI (`freefall routines list|run|delete`) and generalize beyond search-only fields with parameterized variables (e.g., `"run invoice for <client>"`).

- [x] **2. Supercharge MCP Server (`src/freefall/mcp/__init__.py`)**
  - Add `freefall_elements` (structured AX `#N` element table), `freefall_draw` (Guide overlays), `freefall_inspect` (cropped zoomed region), `freefall_notes`, and `freefall_routines`.
  - Support Private-mode app binding (`freefall_set_target`) and remote brain connections over MCP.

- [x] **3. User-Defined Instant Commands & Voice Macros (`src/freefall/instant.py`)**
  - Add a `[macros]` / `[instant]` table in `config.toml` and a Settings UI editor so users can map custom phrases in any language to key combos, URLs, app launches, or saved routines (~1 ms, no LLM call).

- [x] **4. On-Device Wake Word (Hands-Free Without Live-Mode Cloud Costs)**
  - Add a lightweight local ONNX wake-word detector (e.g., `"Hey"`) running on the existing `onnxruntime` (`local-stt`) stack, feeding into local VAD + on-device STT for zero-cost, 100%-private hands-free activation.

- [x] **5. Live Cost & Token Meter + Spend Guardrails**
  - Track token usage and estimated cost across all planner, decider, STT, and Live backends (`src/freefall/live/base.py` pricing + provider usage).
  - Display live session spend in the menu-bar popover and enforce configurable daily/session budget caps.

- [ ] **6. Live Mode Cost-Saving & Reliability Upgrades (`src/freefall/live/`)**
  - Add smart idle gating (pause or drop FPS/audio streaming when the user is silent and the screen hasn't changed).
  - Verify and harden `openai-realtime` and `qwen` live backends, and support local/open multimodal realtime servers.

- [ ] **7. Smart Post-Action Verification & Self-Healing Retries**
  - When a click/type in Background or Drive mode produces no screen or AX change within `app_response_timeout_s`, automatically crop-inspect (`inspect`) or escalate to grounding (`find` / Dexter pointer lane) before burning another full planner turn.

- [ ] **8. Visual Run Replay & Trace Debugger**
  - Upgrade `freefall replay` with a visual trace viewer (local HTML report or macOS window) showing captured frames, AX element bounding boxes, streamed command lines, safety-gate verdicts, and the 6 latency clocks side by side.

- [x] **9. Browser DOM / CDP Bridge for Web Apps**
  - Implemented `src/freefall/browser_cdp.py` (`CompanionBrowser`, half-screen Brave/Chromium launcher on `127.0.0.1:9222`, glowing 2nd virtual cursor inside the page, zero-focus-steal CDP DOM clicks/typing/scroll with password-field refusal & destructive-action confirmation), wired into `Session`, `freefall companion`, `freefall_companion` MCP, and the Hey menu-bar `"Split-Screen Browser"` button.

- [ ] **10. macOS Shortcuts / App Intents & AppleScript Safe Bridge**
  - Allow `Hey` to invoke explicitly allowlisted macOS Shortcuts or structured App Intents so native automations run directly without fragile UI clicking.

- [ ] **11. Windows & Linux Desktop UI, Drive Mode Consent & Guide Drawing Overlays**
  - Implement interactive Drive-mode consent UI (`TODO(drive)` in `clients/core/src/runner.rs`) and Guide-mode screen overlays (`TODO(draw)` in `clients/core/src/lines.rs` & `clients/protocol/src/lib.rs`), plus tray/push-to-talk parity for `freefall-windows` and `freefall-linux`.

- [ ] **12. Rust Brain Migration (LAST — Deferred Until All Features Above Are Built & Stable)**
  - Continue porting the remaining Python brain (`instant`, session server, HTTP providers, planner loop) into `clients/brain/` so installers no longer need a bundled Python `.venv`.
