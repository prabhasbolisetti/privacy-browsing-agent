# Context Fusion + Privacy Module

**Dev 3 component** of the SIH privacy-preserving browser vision agent pipeline.

Sits between the input sources (DOM, VLM, OCR) and the LLM action planner.
Fuses three separate JSON payloads describing the same screen, classifies
sensitive elements, and redacts all PII before anything leaves the device.

---

## Pipeline position

```
UI Dev 1 (DOM)  ──┐
Dev 1    (VLM)  ──┼──▶  [This module: POST /sanitize]  ──▶  Dev 4 (LLM planner)
Dev 2    (OCR)  ──┘
```

---

## Project structure

```
├── api.py                        FastAPI service (POST /sanitize)
├── pipeline.py                   Orchestrator — sanitize_screen_context()
├── fusion.py                     IoU-based element merge / dedup
├── sensitivity.py                Sensitivity classification rules
├── redaction.py                  Text + image redaction functions
├── schemas.py                    Pydantic models for all I/O shapes
├── config/
│   └── redaction_policy.json     Externalized redaction policy table
├── tests/
│   ├── conftest.py               Shared fixtures
│   └── test_pipeline.py          Pytest suite (8 scenario groups)
└── requirements.txt
```

---

## Setup

**Python 3.10+ required.**

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt
```

---

## Running the API server

```bash
uvicorn api:app --host 127.0.0.1 --port 8000 --reload
```

The service binds to `localhost` only — it makes **no external network calls**.

Interactive docs: http://127.0.0.1:8000/docs

---

## Example `curl` request

### JSON-only (no screenshot)

```bash
curl -s -X POST http://127.0.0.1:8000/sanitize \
  -H "Content-Type: application/json" \
  -d '{
    "dom": {
      "elements": [
        {
          "dom_id": "email-input-1",
          "tag": "input",
          "input_type": "email",
          "label": "Email Address",
          "value": "john.doe@gmail.com",
          "bbox": [120, 340, 300, 370],
          "attributes": {"name": "email", "autocomplete": "email"}
        },
        {
          "dom_id": "password-input-1",
          "tag": "input",
          "input_type": "password",
          "label": "Password",
          "value": "hunter2",
          "bbox": [120, 380, 300, 410],
          "attributes": {"name": "password"}
        },
        {
          "dom_id": "submit-btn-1",
          "tag": "button",
          "input_type": null,
          "label": "Submit",
          "value": "Submit",
          "bbox": [200, 420, 280, 450],
          "attributes": {}
        }
      ]
    },
    "vlm": {
      "screen_description": "A login form with two fields and a photo top-right.",
      "detected_regions": [
        {"label": "face", "bbox": [500, 20, 580, 100], "confidence": 0.92, "text": null},
        {"label": "button", "bbox": [200, 420, 280, 450], "confidence": 0.98, "text": "Submit"}
      ]
    },
    "ocr": {
      "text_blocks": [
        {"text": "john.doe@gmail.com", "bbox": [120, 340, 300, 370], "pii_type": "email",         "confidence": 0.95},
        {"text": "********",           "bbox": [120, 380, 300, 410], "pii_type": "password_mask", "confidence": 0.99},
        {"text": "Submit",             "bbox": [200, 420, 280, 450], "pii_type": null,            "confidence": 0.0}
      ]
    }
  }' | python -m json.tool
```

### Expected response (abbreviated)

```json
{
  "elements": [
    {
      "id": "email-input-1",
      "type": "input",
      "subtype": "email",
      "label": "Email Address",
      "value": "j***@g***.com",
      "bbox": [120, 340, 300, 370],
      "interactive": true,
      "sensitive": true,
      "redaction_applied": "masked"
    },
    {
      "id": "password-input-1",
      "type": "input",
      "subtype": "password",
      "label": "Password",
      "value": "[REDACTED:PASSWORD]",
      "bbox": [120, 380, 300, 410],
      "interactive": true,
      "sensitive": true,
      "redaction_applied": "masked"
    },
    {
      "id": "submit-btn-1",
      "type": "button",
      "subtype": null,
      "label": "Submit",
      "value": "Submit",
      "bbox": [200, 420, 280, 450],
      "interactive": true,
      "sensitive": false,
      "redaction_applied": null
    },
    {
      "id": "vlm-0",
      "type": "image_region",
      "subtype": "face",
      "label": "face",
      "value": null,
      "bbox": [500, 20, 580, 100],
      "interactive": false,
      "sensitive": true,
      "redaction_applied": "blackboxed"
    }
  ],
  "screen_summary": "A login form with two fields and a photo top-right.",
  "redaction_log": {
    "total_elements": 4,
    "redacted_count": 3,
    "by_type": {"email": 1, "password": 1, "face": 1},
    "skipped_blocks": []
  },
  "redacted_screenshot_base64": null
}
```

### With a screenshot (PowerShell)

```powershell
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes("screenshot.png"))
$body = @{
    dom = @{ elements = @() }
    vlm = @{
        screen_description = "Page with a face"
        detected_regions = @(
            @{ label = "face"; bbox = @(50, 50, 150, 150); confidence = 0.9; text = $null }
        )
    }
    ocr = @{ text_blocks = @() }
    screenshot_base64 = $b64
} | ConvertTo-Json -Depth 10

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/sanitize" `
    -ContentType "application/json" -Body $body |
    Select-Object -ExpandProperty redacted_screenshot_base64 |
    ForEach-Object { [IO.File]::WriteAllBytes("redacted.png", [Convert]::FromBase64String($_)) }
```

---

## Running tests

```bash
pytest tests/ -v
```

All 8 scenario groups (matching spec section 12) should pass.

For a quick timing check of the JSON path:

```bash
pytest tests/ -v -k "not ImageRedaction" --tb=short
```

---

## Configuration

### Redaction policy — `config/redaction_policy.json`

Change a strategy or placeholder here without touching any pipeline code.

| Key section | Controls |
|---|---|
| `pii_types` | Text redaction strategy per OCR `pii_type` |
| `vlm_labels` | Image redaction strategy per VLM label (e.g. `"face"`) |
| `dom_input_types` | Redaction for sensitive HTML `input_type` values |
| `image_redaction` | Default method (`"blackbox"` or `"blur"`) + blur radius |
| `fusion.iou_threshold` | Minimum IoU to match elements across sources (default `0.5`) |
| `fusion.ocr_min_confidence` | OCR blocks below this are logged but not used for PII decisions (default `0.5`) |

### Text strategies

- `"full"` — replace entire value with the `placeholder` string
- `"partial"` — domain-specific masking (currently email: `j***@g***.com`)

### Image strategies

- `"blackbox"` — fill region with solid black
- `"blur"` — Gaussian blur (`blur_radius` pixels)

---

## Sensitivity classification rules (summary)

An element is **sensitive** if any of these fire:

1. `input_type` ∈ `{password, email, tel, credit-card}`
2. DOM `name` or `id` attribute contains a keyword: `ssn`, `card`, `phone`, `email` (substring, case-insensitive) — **not** applied to display text
3. Matched OCR block has a non-null `pii_type` (above confidence threshold)
4. VLM region label is `face`

**False-positive guard:** keyword matching on attributes is suppressed for `button` and `a` tags (e.g. a button named `email-us-button` is not sensitive).

---

## Assumptions documented in code

| Location | Assumption |
|---|---|
| `fusion.py` | OCR blocks with `bbox=None` are kept as orphan text elements but excluded from IoU matching |
| `fusion.py` | VLM regions with `bbox=None` are excluded from IoU matching entirely |
| `sensitivity.py` | `button` and `a` tags are exempt from attribute-keyword sensitivity (false-positive guard) |
| `redaction.py` | Unknown `pii_type` values fall back to full redaction as the safe default |
| `pipeline.py` | Image-level redaction only fires for `pii_type == "face"`; extend `_IMAGE_PII_TYPES` for others |
| `pipeline.py` | `sanitize_screen_context()` never raises — all errors are caught, logged, and added to `skipped_blocks` |

---

## Dependencies

```
fastapi
uvicorn[standard]
pydantic>=2.0
Pillow
pytest
httpx          # for FastAPI test client (optional)
```
