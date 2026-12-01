# Privacy Vision Agent

A privacy-preserving, hybrid Vision-Language + DOM browser automation agent built as a Chrome Extension with a local FastAPI + Ollama backend. It autonomously executes multi-step web workflows (such as searching, filtering, selecting products, and managing carts on e-commerce sites like Flipkart) while redacting Personally Identifiable Information (PII), sensitive input fields, and faces/people locally before any context leaves the browser.

---

## What Problem It Solves

Modern autonomous browser agents rely on sending full screenshots and raw DOM trees to cloud LLMs, creating major privacy, latency, and reliability risks:
1. **Sensitive Data Exposure:** Passwords, payment inputs, personal addresses, and faces visible on screen are leaked in raw screenshots and DOM payloads.
2. **High Cloud Latency & Cost:** Sending every step to remote vision models adds multi-second delays per action and recurring API costs.
3. **Brittle Web Automation:** Pure vision agents struggle with dynamic layouts and small UI targets, while pure DOM scripts break when page structures shift.

**Privacy Vision Agent** solves these problems by combining:
* **Local Client-Side Sanitization:** Masks sensitive DOM fields, PII text, and faces/people via WebGPU/WASM directly in Chrome before sending context to the planner.
* **Hybrid Fast-DOM + Local VLM Planning:** Executes deterministic e-commerce steps (search, submit, product link selection, add-to-cart) in `<5ms` via DOM heuristics, falling back to a local Ollama Vision-Language Model (`qwen2.5vl:3b` / `qwen3-vl:8b`) only when visual reasoning is needed.
* **Policy Guardrails:** Blocks actions on sensitive/redacted fields by default and supports step-by-step confirmation before execution.

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Browser Extension (Client)** | Chrome Extension (Manifest V3), Side Panel UI, Service Worker (`background.js`), Content Scripts (`dom-extractor.js`, `action-executor.js`), Offscreen Canvas |
| **Client-Side Privacy & Redaction** | Local DOM PII Sanitizer (`[REDACTED_INPUT]`, `[REDACTED_PII]`), WebGPU / WASM Face & Person Detection & Masking |
| **Backend Server** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2 (`ConfigDict(extra="forbid")`), `httpx` |
| **Local Vision-Language Model** | Ollama (`http://127.0.0.1:11434`), `qwen2.5vl:3b` (with dynamic `num_ctx` scaling across `8192` / `16384` / `24576` token buckets) |
| **Planning & Grounding** | Hybrid `AgentPlanner` (Fast DOM Heuristic Path + VLM Fallback), `FusionMatcher`, `PrivacyActionPolicy` |

---

## Architecture Overview

```text
[Active Chrome Tab]
   ├── Content Script: Extracts visible DOM elements + masks PII fields
   ├── Service Worker: Captures visible tab (rate-paced) + manages tab focus
   └── Offscreen WebGPU/WASM: Blurs/masks faces & people on screenshot
          │
          ▼ (Sanitized Screenshot + Compact DOM JSON)
[FastAPI Backend — [http://127.0.0.1:8000/agent/step](http://127.0.0.1:8000/agent/step)]
   ├── 1. Fast DOM Path (~0ms VLM): Sub-5ms heuristic matching for search, product links & cart
   ├── 2. VLM Fallback (Ollama): Dynamic num_ctx visual reasoning on sanitized image + DOM
   ├── 3. Fusion & Grounding: Maps VLM output back to live DOM element IDs & bounding boxes
   └── 4. Privacy Action Policy: Enforces sensitive-field blocks & approval rules
          │
          ▼ (Atomic UICommand: click | type | scroll | select | press_key | done)
[Chrome Action Executor] ──► Executes action on active page & logs latency/redactions