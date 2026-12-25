# Privacy Vision Agent review notes

This is a handoff for a second code review. The [README](../README.md) has the setup steps and current screenshots. The [one-minute demo](privacy-vision-demo.mp4) was recorded before the chat panel and the capture-size fix described in section 5.

## The project in brief

Privacy Vision Agent is a Chrome extension with a local Python planner. A user types a goal in a chat panel. The agent repeats one loop until it finishes, stops or needs help:

1. **Mask.** [The extractor](../extension/content/dom-extractor.js) lists page controls and finds private text. [The redactor](../extension/offscreen/offscreen.js) covers that text and any detected people in the screenshot.
2. **Plan.** [Page rules](../server/app/planner/dom.py) choose an action for simple goals. A [local vision model](../server/app/vision/ollama_vlm.py) handles the rest.
3. **Check.** [The policy](../server/app/planner/policy.py) blocks sensitive targets. The user approves or cancels.
4. **Act.** [The executor](../extension/content/action-executor.js) confirms the control is unchanged, then acts. The loop starts again with a fresh look at the page.

## What changed and why

### 1. Replace site-specific shortcuts

The old shortcut read product URL fragments and treated some unrelated or failed actions as evidence that a search happened. It could also match the input itself as the search button.

[The new DOM planner](../server/app/planner/dom.py) uses control type, accessible labels, opaque form IDs, result structure, pagination relationships, current values and successful history. A search field and its submit button are distinct candidates. Enter is bound to a particular field. Ordinals refer to visible candidate links in document order. Ties and unsupported conditions such as a price ceiling can go to the model. No automatic “add to cart” behavior remains.

[The planner coordinator](../server/app/planner/planner.py) sends both routes through the same policy. Model grounding uses the actual viewport dimensions with the existing matcher. A known ID stays subject to policy even when another element scores better. A model stop without confirmed completion becomes a blocked response.

### 2. Hide private data in both representations

The browser must protect the text payload as well as pixels. [The shared client rules](../extension/content/privacy.js) detect common Aadhaar, PAN, UPI and Indian mobile formats. [The extractor](../extension/content/dom-extractor.js) checks field metadata and values, scans inline text fragments together and maps matches back to text ranges. An Aadhaar number split over multiple spans can therefore require several masks. The page origin replaces the full URL and raw link destinations stay in Chrome.

Goals containing recognized private patterns are rejected before capture. [The Python scrubber](../server/app/privacy.py) provides a second pass for prompt text and model output. [The shared examples](../shared/privacy-cases.json) exercise both implementations, including nonbreaking spaces and ordinary text that should remain visible. Real-world recall remains unmeasured.

### 3. Stop if person masking fails

The initial Chrome run downloaded the model but could not import the ONNX `asyncify` loader. The old build copied only some loader pairs. The old warmup message also had different names in the sender and receiver.

[The build](../extension/build.mjs) now copies each installed SIMD loader with its matching WASM file. [The offscreen document](../extension/offscreen/offscreen.js) tries WebGPU or WASM and masks detected people with opaque fills. It rejects failed initialization, errors during inference, malformed detections and invalid boxes. An empty list from successful inference is allowed.

[The service worker](../extension/background/service-worker.js) warms up before capture, checks the tab and mask geometry and refuses a missing or DOM-only redaction response. The request schema rejects the old DOM-only backend. A client-supplied backend label cannot prove that masking occurred. The local server still depends on a trusted extension.

The executor also checks that the approved element reference and control state still match the saved snapshot. An error stops the loop. It does not retry clicks when navigation disconnects the original document.

### 4. Fix test routing and constrain the model

The baseline was **10 passed and 3 failed**. All three failing endpoint tests injected a model but sent a straightforward search goal that the shortcut intercepted. The underlying fallback also lost page context and policy explanations. The integration tests now choose `use_fast_path=False` to exercise the injected model. Their assertions remain intact. [New tests](../server/tests/test_planner.py) separately run the default route, verify that clear matches avoid inference and check that a masked target is blocked even on that route.

The original prompt asked for numeric IDs, while Chrome emitted strings such as `agent-6`. [The new prompt and output schema](../server/app/vision/ollama_vlm.py) distinguish page observations from instructions, carry recent actions and public dropdown labels, and restrict model generation to candidate IDs by action. The client still checks the command against the live control before executing it.

### 5. Move to a chat panel and refuse misaligned screenshots

[The side panel](../extension/sidepanel/sidepanel.js) is now a conversation with the message box at the bottom. Approval appears inside the chat, and finished steps keep their masked screenshot and timings. [The wording helpers](../extension/sidepanel/format.js) turn commands and raw errors into plain sentences. Page and planner text is inserted as text, never as HTML.

The worker now reports why a run ended. Before, Stop appeared as an error and a run that used all its steps ended silently. The panel also messages the worker every 20 seconds during a run, because Chrome can stop an idle worker after about 30 seconds and a pending approval lives in its memory. That expiry follows documented Chrome behavior. It was not reproduced here.

Reviewing the new preview exposed a masking failure. On a pinch-zoomed page, the masks landed beside the private text and the request would still have been sent. The worker now refuses pinch-zoomed pages, and the redactor refuses a capture whose size does not match the page.

After an extension update, Chrome can show the new panel while the old worker keeps running. The panel now checks a version number and offers a reload. The worker also waits for a loading page and looks again if navigation interrupts reading. It never repeats an action.

The earlier browser tests had a related flaw. Their fixed viewport was 900 pixels tall while Chrome captured 813, so masks were misplaced in the tests. The privacy check still passed because it only confirmed that the mask positions were dark. The tests now use a real window. The new check colors the private text magenta and requires zero magenta pixels in the preview, then confirms that it can detect unmasked text in that color. In a normal window without pinch zoom, masks aligned at 1x and 2x pixel density.

### 6. Run several tasks from one message

[The splitter](../extension/background/tasks.js) turns one message into at most 10 tasks. The worker runs each with its own planning history and stops at the first problem. Messages containing a condition stay whole. “Go to” opens only an address typed by the user, in the current tab, with the same approval.

**Approve all** lasts for one message. The payment check still asks, but it relies on keywords in the planned step, so it can miss a payment button with an unusual label.

## Measured results

Tests ran on **25 December 2026** on macOS arm64. The browser checks used Playwright, Chrome for Testing 148.0.7778.96, a 1360 × 900 window, temporary profiles, a loopback FastAPI instance and the real `Xenova/yolos-tiny` detector on WebGPU.

| Check | Observed outcome |
| --- | --- |
| Python, including the original suite | 87 passed |
| Node.js extension tests | 110 passed |
| Extension build | Passed, four ONNX loader and WASM pairs copied |
| Synthetic privacy checks | All five groups passed, including leftover-pixel and pinch-zoom checks |
| Chat panel in Chrome | All nine groups passed |
| Messages with several tasks | 4 of 4 passed on live sites, one run each, from a blank tab |
| Public website benchmark | 5 of 5 scoped goals passed, 7 actions, no Ollama calls |
| Separate Ollama fallback | Native dropdown changed to Hindi on the synthetic page |

### Five live websites

[The benchmark](../browser-tests/smoke.py) launches the unpacked extension and sends goals through its service worker. Playwright checks page state independently. The script caps the number of steps at the expected action count, so this measures the resulting action sequence and destination. The local report test separately checks the agent's final stop. A request for Ollama during the five-site benchmark counts as a failure.

| Starting page | Goal | Actions | Verified outcome |
| --- | --- | --- | --- |
| [Wikipedia](https://www.wikipedia.org/) | Search for Solar System | Type, click | Reached the Solar System article |
| [Books to Scrape](https://books.toscrape.com/) | Open the first result | Click | Reached the detail URL for *A Light in the Attic* |
| [Quotes to Scrape](https://quotes.toscrape.com/) | Go to the next page | Scroll, click | Reached `/page/2/` |
| [Selenium web form](https://www.selenium.dev/selenium/web/web-form.html) | Fill Text input with Bengaluru | Type | Field value was `Bengaluru`. The form remained unsubmitted. |
| [Python documentation](https://docs.python.org/3/) | Click Tutorial | Click | Reached the tutorial URL |

The first attempt passed 4 of 5. The Quotes link was below the viewport. The planner now scrolls once to look for pagination and checks the new viewport. The rerun and the final verification both passed 5 of 5. These same cases informed development, so an independent evaluation is still needed. The result applies to these goals, layouts and test conditions.

These timings come from the run before the chat panel was added. In its final seven actions, logged server planning times ranged from **0.3 to 1.2 ms**. Client redaction took **700.4 to 1,501.5 ms** per action. Other browser checks were running concurrently. Those figures exclude network navigation, human approval and model warmup. They should not be presented as total task latency.

### Local privacy and model checks

[The privacy script](../browser-tests/check_privacy.py) verifies that selected synthetic identifiers and secrets are absent from the extracted text, then samples pixels inside the masks and looks for uncovered private text in the encoded WebP preview. It also confirms that a pinch-zoomed page is blocked. It checks native selection and a four-step search, submit, open and stop sequence. Finally it changes the proposed search input to a password input while approval is pending. The stale action was rejected and the field value stayed unchanged.

[The model script](../browser-tests/check_model.py) sends “Use the language picker to switch to Hindi” to the real local `qwen2.5vl:3b` model. Early attempts clicked the dropdown or proposed typing. After the action-specific schema change, two runs returned a select command and Chrome confirmed the value. The model calls took 14.53 and 18.47 seconds. A third run after the panel change took 15.26 seconds. One goal gives limited evidence about other model tasks.

The extension's offline tests simulate model loading and inference failures, malformed boxes, an active-tab change, a scroll during capture, a non-local endpoint and a legacy DOM-only response. These use test doubles. Person-detection recall and a real hardware failure were not measured.

### Chat panel checks

[The panel script](../browser-tests/check_ui.py) works the real controls in Chrome. It covers planner status, rejection of personal data in a goal, a three-step approval flow, Cancel, Stop, the masking preview, an offline planner and widths from 320 to 640 pixels. It opens the panel page in a tab, so Chrome's own docked side panel still needs a manual look.

## What still needs scrutiny

- The server allows any web origin by default through `CORS_ALLOW_ORIGINS=*` and has no authentication. A site you visit could call the local planner while it runs.
- File attachments are a placeholder. Adding them needs masking for file contents first, because the current rules only cover the page.

- Result detection can confuse unrelated headings, sponsored links or repeated links in the same card. Only the first 60 visible elements reach the model. A custom widget may require interaction patterns outside the supported actions.
- Click dispatch is weaker evidence than verifying the destination. The public benchmark checks destinations independently. More goals should have explicit postconditions inside the agent.
- The text rules can miss obfuscated values, unsupported formats and private details rendered as pixels. There is no OCR. Layout checks reduce capture races but cannot make a moving page atomic.
- A local detector can miss people. A passing synthetic page does not establish full privacy. Leave sensitive actions disabled, review each action and avoid real accounts when testing.
- The extension has broad host access. The Ollama endpoint is configurable. Evaluate narrower permissions and local-service access controls before wider use.

## Prompt for a second review

> Review this repository as a browser automation and privacy project. Read README.md and docs/REVIEW.md, inspect both tracked changes and new files, and run the offline tests. Trace a search across the extractor, service worker, planner, policy and executor. Check whether either route can leak an identifier through screenshots, metadata, prompts, history, logs or errors. Look for cases where a stale target, a failed model, an unrelated link or an unsupported constraint could produce the wrong action or a false success. Evaluate whether the five-site benchmark and the separate model test support the README claims. Report reproducible findings in severity order with file locations, a failing test idea and the smallest useful fix. Distinguish measured results from untested assumptions.
