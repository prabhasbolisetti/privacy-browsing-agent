# Privacy Vision Agent

A Chrome extension that does small browsing tasks from a chat panel, and masks sensitive page content before its planner sees the page. Give it a goal such as **“Search for cloud and open the first result”**. It proposes one step at a time, shows you the masked screenshot it used, and waits for your approval. The planner and the optional AI model both run on your computer.

| Ask | Approve | Follow each step | See what was masked |
| --- | --- | --- | --- |
| ![Chat panel with suggested goals and a message box at the bottom](docs/images/panel-welcome.png) | ![Card asking to approve typing cloud into Search reports](docs/images/panel-approval.png) | ![Three tasks completed from one message](docs/images/panel-bulk.png) | ![Page preview with account numbers covered by black boxes](docs/images/panel-masking.png) |

**Built with** Chrome Manifest V3, JavaScript, Transformers.js on WebGPU or WASM, Python, FastAPI, Pydantic and Ollama.

[Read the test results and review notes](docs/REVIEW.md) · [Watch the earlier demo](docs/privacy-vision-demo.mp4), recorded before the chat panel was added

## Who it is for

- **People who repeat small web tasks:** describe a sequence once, such as opening a site, searching and going to a result, instead of clicking through it.
- **People careful about private data:** see how common Indian identifiers such as Aadhaar, PAN, UPI IDs and mobile numbers can be masked before an AI model sees a page.
- **Developers building browser agents:** reuse or study the masking, approval, stale-page checks and local planning.
- **Students and researchers:** run a complete browser agent locally, without a paid AI service.

This is a working prototype for learning and experiments. It is not ready for banking, purchases or other important accounts. It acts on pages. It does not summarize them, export data or crawl sites. Follow the terms of each website, since some do not allow automation.

## How it fits together

```mermaid
flowchart LR
  A[Your message] --> B[Split into tasks]
  B --> C[Read the page and mask private details]
  C --> D{Do page rules match?}
  D -- Yes --> F[Safety policy]
  D -- No --> E[Local Ollama model]
  E --> F
  F --> G[You approve]
  G --> H[Act in Chrome]
  H --> C
```

## What works

| Example goal | What the agent looks for |
| --- | --- |
| `Search for Solar System` | A visible search input and a search button associated with it, or Enter on that field |
| `Search for cloud and open the first result` | Successful search steps followed by a link in a result list, article or heading |
| `Open the second result` | The requested position among eligible visible results, in DOM order |
| `Fill City with Bengaluru` | A uniquely labeled, editable public field |
| `Select Hindi from Language` | An exact option on a native dropdown |
| `Click Tutorial` | A uniquely named link or button |
| `Go to books.toscrape.com` | The address you typed, opened in the current tab |
| `Go to the next page` | A next link or pagination label, with one scroll to look below the fold |

The rule-based planner uses page structure and action history. It has no domain allowlist, product URL pattern or automatic cart action. More complex goals can go to Ollama. For example, the rules defer a price-constrained search so the planner can consider the limit.

## The chat panel

- **Message box:** Enter sends a goal and Shift+Enter adds a line. While the agent works, the send button becomes Stop.
- **Ask first:** On by default, so every action needs approval. When it is off, the agent still asks about steps it recognizes as payment or checkout.
- **Plus menu:** Preview the masking on the current page, or run only one step of a goal. **Attach files** is a placeholder for a later version and does nothing yet.
- **Details:** Each finished step can show its masked screenshot, its timings and whether page rules or the local model chose it.
- **Settings:** Planner address, step limit, person detector and the sensitive-field override.

### Several tasks in one message

```text
Go to books.toscrape.com, click Travel, open the second result, then go to quotes.toscrape.com and go to the next page
```

The agent splits the message into up to 10 tasks and runs them in order. Separate tasks with commas, “then”, “and” or new lines, and start each with an action such as go to, search, click, fill or select. **Approve all steps in this message** on the first card lets the rest run without stopping. Steps recognized as payment or checkout still ask. If one task fails, the later ones do not run.

A message containing a condition such as “if” or “without” is not split, so the condition is never dropped. Put text that contains commas or commands in quotes.

The agent does not remember earlier messages, and closing the panel clears the chat. The panel follows your light or dark theme and your reduced-motion setting.

## Try it locally

Use a recent Chrome build, Node.js 20 or newer with npm, and Python 3.11 or newer. Run the commands from the repository root in a POSIX shell.

### 1. Build the extension

```sh
cd extension
npm ci
npm run build
cd ..
```

The build bundles Transformers.js and copies matching ONNX Runtime JavaScript and WASM files to `extension/dist/`. Load the **extension** directory in Chrome, including its manifest and the generated files.

### 2. Start the local planner

```sh
python3 -m venv server/.venv
source server/.venv/bin/activate
python -m pip install -r server/requirements.txt
cd server
test -f .env || cp .env.example .env
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The DOM rules work without an Ollama daemon. To enable the local model fallback, install Ollama and start `ollama serve` if it is not already running. In a separate terminal run `ollama pull qwen2.5vl:3b`, matching `server/.env.example`. Check [the local health endpoint](http://127.0.0.1:8000/health) for both `ollama.reachable` and `ollama.model_available`. The top-level status only indicates that FastAPI is up. Keep `OLLAMA_HOST` on loopback to keep inference local.

### 3. Open the synthetic demo

In a second terminal at the repository root, serve only the example pages.

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory test-page
```

1. In `chrome://extensions`, enable **Developer mode**, choose **Load unpacked** and select `extension/`. Reload the extension and refresh open test tabs after rebuilding.
2. Open [the report library](http://127.0.0.1:8080/reports.html) and click the extension icon. The panel should say **Ready**. Keep **Ask first** on.
3. Open **Settings** and choose **Load now** beside Person detector. The first run downloads the person detector from Hugging Face. Wait for WebGPU or WASM. This detector runs inside Chrome and is separate from Ollama.
4. Choose **Show me what gets masked here**. Check the four account identifiers in the preview. A single identifier split across several spans can produce multiple boxes.
5. Enter `Search for cloud and open the first result` and send it. Approve typing, submitting, then opening **Cloud capacity review**. The page should say **Opened report**. **Run only one step** in the plus menu does a single action with a fresh history.
6. Try `Select Hindi from Language` or open [the larger privacy test page](http://127.0.0.1:8080/privacy-test.html) for password fields, marked text, an open shadow root and remote sample portraits.

## How a step works

1. **Chrome prepares the page.** The content script collects controls, labels, form relationships and viewport coordinates. It strips URL paths, queries and fragments, omits raw link destinations, and masks recognized private text and sensitive inputs.
2. **Chrome prepares the image.** The service worker checks the active tab and compares mask positions across the capture. It refuses pinch-zoomed pages. The offscreen document runs `Xenova/yolos-tiny` and covers detected people and DOM regions with opaque boxes. A missing detector, failed inference, invalid result or a capture whose size does not match the page stops the run. Zero detections after successful inference is valid.
3. **FastAPI chooses one action.** The extension posts the masked image, sanitized DOM, goal and recent actions to `POST /agent/step` on the local server. The deterministic planner tries first. Ollama receives a reduced prompt and the masked image when that route cannot select a command. The structured output lists eligible element IDs for each action.
4. **Policy and approval gate execution.** The policy checks the target, redactions and proposed value. The executor verifies the saved element reference and field state after approval. A failed command stops the run. Each subsequent step observes the page again.

## Privacy boundaries

- Text rules cover Aadhaar-shaped numbers, PAN, UPI IDs, Indian mobile numbers including compact and `+91` formats, email, card-like numbers and SSN-like text. They recognize patterns and can over-mask public values or miss unfamiliar formats. They do not validate identities.
- **The original page stays visible in your browser.** Masking applies to the planner payload and preview. Chrome captures the raw viewport locally before masking. A successful detector run cannot guarantee every person was found. This is a person detector, with no separate face detector or OCR for text in images, video or canvas.
- The extension requests broad site access. Use a separate test profile and synthetic data. Unrecognized private text, custom widgets, closed shadow roots, moving content and unusual frame layouts remain risks. Cross-origin frames that the extractor cannot inspect are covered as a region.
- Review approvals before executing. Approval applies to the action **after** the masked context reaches the planner. Never put passwords, API keys or real personal details into goals. The chat keeps accepted goals and commands until you close the panel. The optional sensitive-action override weakens target protection.
- The extension accepts loopback planner URLs. The server has no authentication and accepts requests from any web origin by default, so a site you visit could call it while it runs. Stop it when you are not using the agent, or limit it by setting `CORS_ALLOW_ORIGINS=http://localhost` in `server/.env`. Extensions are still allowed. Its Ollama host is configurable. Keep both services local. No hosted AI API key is required.

## Run the tests

From the repository root with the virtual environment active, run the offline suites.

```sh
python -m pytest -q
(cd extension && npm test && npm run build)
```

For browser checks, install the additional dependencies and Chromium once.

```sh
python -m pip install -r browser-tests/requirements.txt
python -m playwright install chromium
python browser-tests/check_privacy.py
python browser-tests/check_ui.py
python browser-tests/smoke.py
python browser-tests/check_model.py
```

Each browser script starts its own temporary Chrome profile and loopback FastAPI instance. The detector download needs network access. The smoke test visits five public sites and disables Ollama so a fallback counts as a failed DOM match. The privacy and panel checks use synthetic content. Only `check_model.py` requires a running Ollama with the selected vision model. The scripts use fixed, public test actions and disable per-action approval except where the approval flow itself is being checked.

## Results and limits

On 25 December 2026, the five-site smoke test verified **5 of 5 scoped goals** in Chrome for Testing. It checked destination URLs or a field value. This is a small compatibility sample, and site changes can alter the outcome. It does not establish a success rate for general browsing, a privacy recall score or a latency guarantee.

The rules currently recognize a limited set of English commands. Results are ordered by the DOM and only visible candidates count. Complex filters, custom dropdowns, authentication flows and ambiguous controls can require model reasoning or manual input. A click receipt confirms dispatch. The browser tests separately check the outcome.

| If this happens | Check |
| --- | --- |
| Model warmup fails | Rebuild, reload the extension, then check the offscreen console for missing runtime files or a blocked model download. Screenshots stay blocked until detection works. |
| The planner returns HTTP 502 | Check the Ollama health fields, model name and configured timeout. |
| A page or target changed | Let the page settle and restart the goal in the intended tab. |
| The panel says **Reload to finish updating** | Chrome is running the previous worker. Choose **Reload extension**, refresh the website tab and reopen the panel. A rebuild alone does not do this. |
| A page is reported as zoomed | Pinch back to normal size. Normal browser zoom with Cmd or Ctrl and plus is supported. |
| A goal stops after one step | Send it normally instead of using **Run only one step**, and allow enough steps for the final observation. Keep the intended tab active. |

## What could come next

- Restrict the local server to this extension by default
- Answer questions about a page, such as listing or summarizing what it shows
- Read text inside images so that it can be masked too
- Attach files, with masking for their contents
- Test on a larger set of sites that was not used during development

## Contributing

Issues and pull requests are welcome. For a bug, include the goal you typed, the type of page and the text under **Technical details**. Remove any personal information first. Run the offline tests before opening a pull request, and add a test for any change to masking or safety checks.
