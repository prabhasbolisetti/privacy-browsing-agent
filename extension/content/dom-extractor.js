(() => {
  if (window.__PRIVACY_DOM_EXTRACTOR_LOADED__) {
    return;
  }
  window.__PRIVACY_DOM_EXTRACTOR_LOADED__ = true;

  const INTERACTIVE_SELECTOR = [
    "a[href]",
    "button",
    "input",
    "textarea",
    "select",
    "option",
    "summary",
    "[role='button']",
    "[role='link']",
    "[role='textbox']",
    "[role='searchbox']",
    "[role='combobox']",
    "[role='listbox']",
    "[role='checkbox']",
    "[role='radio']",
    "[role='switch']",
    "[role='tab']",
    "[role='menuitem']",
    "[contenteditable='true']",
    "[contenteditable='']",
    "[tabindex]"
  ].join(",");

  const SENSITIVE_INPUT_TYPES = new Set(["password", "email", "tel"]);

  const SENSITIVE_AUTOCOMPLETE_TOKENS = new Set([
    "cc-name",
    "cc-given-name",
    "cc-additional-name",
    "cc-family-name",
    "cc-number",
    "cc-exp",
    "cc-exp-month",
    "cc-exp-year",
    "cc-csc",
    "cc-type",
    "one-time-code",
    "new-password",
    "current-password",
    "street-address",
    "address-line1",
    "address-line2",
    "address-line3",
    "postal-code",
    "bday",
    "bday-day",
    "bday-month",
    "bday-year",
    "email",
    "tel",
    "tel-national",
    "tel-country-code"
  ]);

  const SENSITIVE_ATTR_RE =
    /\b(pass(?:word|code)?|pin|cvv|cvc|csc|card(?:number|holder)?|credit[-_ ]?card|debit|iban|routing|account[-_ ]?num(?:ber)?|ssn|social[-_ ]?security|tax[-_ ]?id|otp|2fa|mfa|secret|api[-_ ]?key|token|dob|birth(?:day|date)?|passport|driver[-_ ]?license|email|e-mail|phone|mobile|tel|address|street|zip|postal)\b/i;

  const PII_TEXT_PATTERNS = [
    {
      reason: "pii_email",
      regex: /[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi
    },
    {
      reason: "pii_ssn",
      regex: /\b\d{3}[-\s]\d{2}[-\s]\d{4}\b/g
    },
    {
      reason: "pii_credit_card",
      regex: /\b(?:\d{4}[-\s]?){3}\d{1,7}\b/g
    },
    {
      reason: "pii_phone",
      regex: /(?:\+?\d{1,3}[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b/g
    }
  ];

  function isElementVisible(el, rect, vw, vh, fullPage = true) {
    if (!rect || rect.width < 2 || rect.height < 2) return false;
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    if (
      style.display === "none" ||
      style.visibility === "hidden" ||
      parseFloat(style.opacity || "1") <= 0.02
    ) {
      return false;
    }
    if (!fullPage) {
      const margin = 120;
      if (
        rect.bottom < -margin ||
        rect.top > vh + margin ||
        rect.right < -margin ||
        rect.left > vw + margin
      ) {
        return false;
      }
    }
    return true;
  }

  function isInViewport(rect, vw, vh) {
    return (
      rect.width > 0 &&
      rect.height > 0 &&
      rect.bottom > 0 &&
      rect.right > 0 &&
      rect.top < vh &&
      rect.left < vw
    );
  }

  function getAssociatedLabel(el) {
    const doc = el.ownerDocument;
    const parts = [];
    const ariaLabel = el.getAttribute("aria-label");
    if (ariaLabel) parts.push(ariaLabel.trim());

    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      for (const id of labelledBy.split(/\s+/)) {
        const ref = doc.getElementById(id);
        if (ref && ref.innerText) parts.push(ref.innerText.trim());
      }
    }

    if (el.id) {
      try {
        const escaped = CSS.escape(el.id);
        const labelEl = doc.querySelector(`label[for="${escaped}"]`);
        if (labelEl && labelEl.innerText) parts.push(labelEl.innerText.trim());
      } catch (_) {
        // ignore CSS.escape edge cases
      }
    }

    const parentLabel = el.closest("label");
    if (parentLabel && parentLabel.innerText) {
      parts.push(parentLabel.innerText.trim());
    }

    const titleAttr = el.getAttribute("title");
    if (titleAttr) parts.push(titleAttr.trim());

    return parts.filter(Boolean).join(" ").replace(/\s+/g, " ").trim();
  }

  function scrubPiiText(text) {
    if (!text) return "";
    let result = text;
    for (const pattern of PII_TEXT_PATTERNS) {
      pattern.regex.lastIndex = 0;
      result = result.replace(pattern.regex, "[REDACTED_PII]");
    }
    return result;
  }

  function detectPiiReasons(el, rawLabel) {
    const reasons = new Set();
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase();

    if (tag === "input" && SENSITIVE_INPUT_TYPES.has(type)) {
      reasons.add(`input_type:${type}`);
    }

    if (autocomplete) {
      for (const token of autocomplete.split(/\s+/)) {
        if (SENSITIVE_AUTOCOMPLETE_TOKENS.has(token)) {
          reasons.add(`autocomplete:${token}`);
        }
      }
    }

    if (el.hasAttribute("data-pii") || el.classList.contains("pii-sensitive")) {
      reasons.add("explicit_pii_marker");
    }

    const attrBlob = [
      el.getAttribute("name") || "",
      el.id || "",
      el.getAttribute("placeholder") || "",
      el.getAttribute("aria-label") || "",
      rawLabel || ""
    ].join(" ");

    const attrMatch = attrBlob.match(SENSITIVE_ATTR_RE);
    if (attrMatch) {
      reasons.add(`attr_keyword:${attrMatch[1].toLowerCase()}`);
    }

    const rawValue = typeof el.value === "string" ? el.value : "";
    const rawText = el.innerText || "";
    const textToInspect = `${rawValue} ${rawText} ${rawLabel}`;
    for (const pattern of PII_TEXT_PATTERNS) {
      pattern.regex.lastIndex = 0;
      if (pattern.regex.test(textToInspect)) {
        reasons.add(pattern.reason);
      }
    }

    return Array.from(reasons);
  }

  function clampBox(rect, vw, vh) {
    const x = Math.max(0, rect.left);
    const y = Math.max(0, rect.top);
    const right = Math.min(vw, rect.right);
    const bottom = Math.min(vh, rect.bottom);
    return {
      x: Math.round(x * 10) / 10,
      y: Math.round(y * 10) / 10,
      width: Math.round(Math.max(0, right - x) * 10) / 10,
      height: Math.round(Math.max(0, bottom - y) * 10) / 10
    };
  }

  function boxesOverlapEnough(a, b) {
    const x1 = Math.max(a.x, b.x);
    const y1 = Math.max(a.y, b.y);
    const x2 = Math.min(a.x + a.width, b.x + b.width);
    const y2 = Math.min(a.y + a.height, b.y + b.height);
    if (x2 <= x1 || y2 <= y1) return false;
    const inter = (x2 - x1) * (y2 - y1);
    const minArea = Math.min(a.width * a.height, b.width * b.height);
    return minArea > 0 && inter / minArea > 0.75;
  }

  function extractContext({ fullPage = true } = {}) {
    const t0 = performance.now();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    const vh = window.innerHeight || document.documentElement.clientHeight || 800;
    const dpr = window.devicePixelRatio || 1;

    const elements = [];
    const piiRegions = [];
    const seenElements = new Set();
    let idCounter = 1;

    function addPiiRegion(region) {
      if (region.box.width < 4 || region.box.height < 4) return;
      const duplicate = piiRegions.some((existing) => boxesOverlapEnough(existing.box, region.box));
      if (!duplicate) {
        piiRegions.push(region);
      }
    }

    function walkRoot(root, offsetX, offsetY, inShadowDom, inIframe) {
      if (!root) return;

      // Clear stale IDs inside this root first
      try {
        const oldTagged = root.querySelectorAll("[data-agent-id]");
        for (const node of oldTagged) {
          node.removeAttribute("data-agent-id");
        }
      } catch (_) {
        // ignore
      }

      // 1. Collect interactive elements
      let candidates = [];
      try {
        candidates = Array.from(root.querySelectorAll(INTERACTIVE_SELECTOR));
      } catch (_) {
        candidates = [];
      }

      for (const el of candidates) {
        if (seenElements.has(el)) continue;
        seenElements.add(el);

        const rawRect = el.getBoundingClientRect();
        const shiftedRect = {
          left: rawRect.left + offsetX,
          top: rawRect.top + offsetY,
          right: rawRect.right + offsetX,
          bottom: rawRect.bottom + offsetY,
          width: rawRect.width,
          height: rawRect.height
        };

        if (!isElementVisible(el, shiftedRect, vw, vh, fullPage)) continue;

        const tag = el.tagName.toLowerCase();
        if (tag === "option") continue;

        const agentId = `agent-${idCounter++}`;
        el.setAttribute("data-agent-id", agentId);

        const rawLabel = getAssociatedLabel(el);
        const piiReasons = detectPiiReasons(el, rawLabel);
        const sensitive = piiReasons.length > 0;

        const rawText = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        const rawPlaceholder = el.getAttribute("placeholder");
        const inputType = el.getAttribute("type");
        const role = el.getAttribute("role");
        const rawHref = tag === "a" ? el.getAttribute("href") : null;

        const sanitizedLabel = sensitive
          ? "[REDACTED_INPUT]"
          : scrubPiiText(rawLabel).slice(0, 120);
        const sanitizedText = sensitive
          ? "[REDACTED_INPUT]"
          : scrubPiiText(rawText).slice(0, 120);
        const sanitizedPlaceholder = sensitive
          ? "[REDACTED_INPUT]"
          : rawPlaceholder
            ? scrubPiiText(rawPlaceholder).slice(0, 80)
            : null;

        let valuePreview = null;
        if (tag === "input" || tag === "textarea") {
          const val = el.value || "";
          if (val) {
            valuePreview = sensitive ? "[REDACTED_INPUT]" : scrubPiiText(val).slice(0, 40);
          }
        } else if (tag === "select" && el.selectedIndex >= 0) {
          const opt = el.options[el.selectedIndex];
          if (opt) {
            valuePreview = sensitive
              ? "[REDACTED_INPUT]"
              : scrubPiiText(opt.textContent || "").trim().slice(0, 40);
          }
        }

        const box = clampBox(shiftedRect, vw, vh);
        const visibleInViewport = isInViewport(shiftedRect, vw, vh);

        elements.push({
          id: agentId,
          tag,
          type: inputType ? inputType.toLowerCase() : null,
          role: role ? role.toLowerCase() : null,
          href: rawHref ? String(rawHref).slice(0, 300) : null,
          label: sanitizedLabel,
          text: sanitizedText,
          placeholder: sanitizedPlaceholder,
          value_preview: valuePreview,
          bbox: box,
          visible: visibleInViewport || fullPage,
          enabled: !el.disabled && el.getAttribute("aria-disabled") !== "true",
          in_shadow_dom: inShadowDom,
          in_iframe: inIframe,
          sensitive,
          pii_reasons: piiReasons
        });

        if (sensitive && visibleInViewport) {
          addPiiRegion({
            source: "dom",
            reason: piiReasons[0] || "sensitive_input",
            score: 1.0,
            element_id: agentId,
            box
          });
        }
      }

      // 2. Scan visible text nodes for PII substrings (emails, SSNs, cards, phones)
      //    using Range.getClientRects() for tight, non-over-masking boxes.
      const doc = root.ownerDocument || root;
      const walkStart = root.body || root;
      if (walkStart && doc.createTreeWalker) {
        const walker = doc.createTreeWalker(walkStart, NodeFilter.SHOW_TEXT, {
          acceptNode(node) {
            if (!node.nodeValue || node.nodeValue.trim().length < 5) {
              return NodeFilter.FILTER_REJECT;
            }
            const parent = node.parentElement;
            if (!parent) return NodeFilter.FILTER_REJECT;
            const pTag = parent.tagName.toLowerCase();
            if (pTag === "script" || pTag === "style" || pTag === "noscript") {
              return NodeFilter.FILTER_REJECT;
            }
            return NodeFilter.FILTER_ACCEPT;
          }
        });

        let textNode;
        while ((textNode = walker.nextNode())) {
          const parent = textNode.parentElement;
          if (!parent) continue;
          const pStyle = doc.defaultView.getComputedStyle(parent);
          if (pStyle.display === "none" || pStyle.visibility === "hidden") continue;

          const textVal = textNode.nodeValue;
          const explicitPiiParent =
            parent.hasAttribute("data-pii") || parent.classList.contains("pii-sensitive");

          if (explicitPiiParent) {
            const range = doc.createRange();
            range.selectNodeContents(textNode);
            for (const rect of range.getClientRects()) {
              const shifted = {
                left: rect.left + offsetX,
                top: rect.top + offsetY,
                right: rect.right + offsetX,
                bottom: rect.bottom + offsetY,
                width: rect.width,
                height: rect.height
              };
              if (isInViewport(shifted, vw, vh)) {
                addPiiRegion({
                  source: "dom",
                  reason: "explicit_pii_text",
                  score: 1.0,
                  element_id: null,
                  box: clampBox(shifted, vw, vh)
                });
              }
            }
            continue;
          }

          for (const pattern of PII_TEXT_PATTERNS) {
            pattern.regex.lastIndex = 0;
            let match;
            while ((match = pattern.regex.exec(textVal)) !== null) {
              const range = doc.createRange();
              range.setStart(textNode, match.index);
              range.setEnd(textNode, match.index + match[0].length);
              for (const rect of range.getClientRects()) {
                const shifted = {
                  left: rect.left + offsetX,
                  top: rect.top + offsetY,
                  right: rect.right + offsetX,
                  bottom: rect.bottom + offsetY,
                  width: rect.width,
                  height: rect.height
                };
                if (isInViewport(shifted, vw, vh)) {
                  addPiiRegion({
                    source: "dom",
                    reason: pattern.reason,
                    score: 1.0,
                    element_id: null,
                    box: clampBox(shifted, vw, vh)
                  });
                }
              }
            }
          }
        }
      }

      // 3. Recurse into shadow roots and accessible same-origin iframes
      let allNodes = [];
      try {
        allNodes = Array.from(root.querySelectorAll("*"));
      } catch (_) {
        allNodes = [];
      }

      for (const node of allNodes) {
        if (node.shadowRoot) {
          walkRoot(node.shadowRoot, offsetX, offsetY, true, inIframe);
        }
        if (node.tagName === "IFRAME") {
          try {
            const frameDoc = node.contentDocument;
            if (frameDoc) {
              const frameRect = node.getBoundingClientRect();
              walkRoot(
                frameDoc,
                offsetX + frameRect.left,
                offsetY + frameRect.top,
                inShadowDom,
                true
              );
            }
          } catch (_) {
            // Cross-origin iframe: safely skip without failing extraction
          }
        }
      }
    }

    walkRoot(document, 0, 0, false, false);

    // Build sanitized page text summary (never expose raw PII text)
    const rawBodyText = (document.body ? document.body.innerText : "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 1200);
    const sanitizedSummary = scrubPiiText(rawBodyText).slice(0, 600);

    const domMs = Math.round((performance.now() - t0) * 100) / 100;

    return {
      page: {
        url: window.location.href,
        title: document.title || "",
        scroll_x: window.scrollX || 0,
        scroll_y: window.scrollY || 0,
        scroll_height: Math.max(
          document.documentElement.scrollHeight || 0,
          document.body ? document.body.scrollHeight : 0
        ),
        viewport_height: vh,
        text_summary: sanitizedSummary
      },
      viewport: {
        width: vw,
        height: vh,
        device_pixel_ratio: dpr
      },
      elements,
      piiRegions,
      dom_ms: domMs
    };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "EXTRACT_DOM_CONTEXT") {
      try {
        const result = extractContext({ fullPage: message.fullPage !== false });
        sendResponse({ ok: true, data: result });
      } catch (err) {
        sendResponse({ ok: false, error: String(err?.message || err) });
      }
      return true;
    }
    return false;
  });
})();