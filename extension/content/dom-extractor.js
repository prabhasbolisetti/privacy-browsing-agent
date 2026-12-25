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
    /\b(pass(?:word|code)?|pin|cvv|cvc|csc|card(?:number|holder)?|credit[-_ ]?card|debit|iban|routing|account[-_ ]?num(?:ber)?|ssn|social[-_ ]?security|tax[-_ ]?id|otp|2fa|mfa|secret|api[-_ ]?key|token|dob|birth(?:day|date)?|passport|driver[-_ ]?license|email|e-mail|phone|mobile|tel|address|street|zip|postal|aadh?aar|adhar|pan|upi|vpa)\b/i;

  const { patterns: PII_TEXT_PATTERNS, scrub: scrubPiiText } = globalThis.agentPrivacy;
  const PRIVATE = "[data-pii], .pii-sensitive";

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
    const doc = el.getRootNode();
    const labelText = node => node.closest(PRIVATE) || node.querySelector(PRIVATE)
      ? "[REDACTED_INPUT]" : (node.innerText || "").trim();
    const parts = [];
    const ariaLabel = el.getAttribute("aria-label");
    if (ariaLabel) parts.push(ariaLabel.trim());

    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      for (const id of labelledBy.split(/\s+/)) {
        const ref = doc.getElementById(id);
        if (ref && ref.innerText) parts.push(labelText(ref));
      }
    }

    if (el.id) {
      try {
        const escaped = CSS.escape(el.id);
        const labelEl = doc.querySelector(`label[for="${escaped}"]`);
        if (labelEl && labelEl.innerText) parts.push(labelText(labelEl));
      } catch (_) {
        // ignore CSS.escape edge cases
      }
    }

    const parentLabel = el.closest("label");
    if (parentLabel && parentLabel.innerText) {
      parts.push(labelText(parentLabel));
    }

    const titleAttr = el.getAttribute("title");
    if (titleAttr) parts.push(titleAttr.trim());

    return [...new Set(parts.filter(Boolean))].join(" ").replace(/\s+/g, " ").trim();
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

    if (el.closest(PRIVATE) || el.querySelector(PRIVATE) || rawLabel.includes("[REDACTED_INPUT]")) {
      reasons.add("explicit_pii_marker");
    }

    const attrBlob = [
      el.getAttribute("name") || "",
      el.id || "",
      el.getAttribute("placeholder") || "",
      el.getAttribute("aria-label") || "",
      rawLabel || ""
    ].join(" ");

    const attrMatch = attrBlob.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_/g, " ").match(SENSITIVE_ATTR_RE);
    if (attrMatch) {
      reasons.add(`attr_keyword:${attrMatch[1].toLowerCase()}`);
    }

    const rawValue = typeof el.value === "string" ? el.value : "";
    const rawText = el.innerText || el.textContent || "";
    const textToInspect = `${rawValue} ${rawText} ${attrBlob}`;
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

  const token = () => crypto.getRandomValues(new Uint32Array(4)).join("-");
  const documentId = token();
  const targets = new Map();
  function fingerprint(el) {
    return JSON.stringify([el.tagName, el.type, el.name, el.href, el.form?.action, el.value,
      el.innerText, getAssociatedLabel(el), el.getAttribute("placeholder"),
      detectPiiReasons(el, getAssociatedLabel(el))]);
  }
  // Element references stay in the isolated content world. The page cannot redirect an
  // approved command by copying or moving a data attribute to a different control.
  globalThis.resolveAgentTarget = (id, snapshot) => {
    const entry = targets.get(id);
    if (!entry || entry.snapshot !== snapshot || !entry.el.isConnected ||
        entry.fingerprint !== fingerprint(entry.el)) {
      throw new Error("Page or target changed since planning. Run the step again.");
    }
    return entry.el;
  };

  function extractContext({ fullPage = true } = {}) {
    targets.clear();
    const snapshot = token();
    const t0 = performance.now();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    const vh = window.innerHeight || document.documentElement.clientHeight || 800;
    const dpr = window.devicePixelRatio || 1;

    const elements = [];
    const piiRegions = [];
    const seenElements = new Set();
    const forms = new Map();
    const summary = [];
    let idCounter = 1;

    function addPiiRegion(region) {
      if (region.box.width > 0 && region.box.height > 0) piiRegions.push(region);
    }

    function walkRoot(root, offsetX, offsetY, inShadowDom, inIframe) {
      if (!root) return;

      const candidates = root.querySelectorAll(INTERACTIVE_SELECTOR);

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
        targets.set(agentId, { el, snapshot, fingerprint: fingerprint(el) });

        const rawLabel = getAssociatedLabel(el) ||
          (["submit", "button"].includes(el.type) ? el.value : "") || "";
        if (el.form && !forms.has(el.form)) forms.set(el.form, `form-${forms.size + 1}`);
        const piiReasons = detectPiiReasons(el, rawLabel);
        const sensitive = piiReasons.length > 0;

        const rawText = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        const rawPlaceholder = el.getAttribute("placeholder");
        const inputType = el.getAttribute("type");
        const searchField = tag === "input" && (
          el.closest('[role="search"], search') || /^(q|query|search|s)$/i.test(el.name)
        );
        const role = el.getAttribute("role") ||
          (searchField ? "searchbox" : el.isContentEditable ? "textbox" : null);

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
            valuePreview = sensitive ? "[REDACTED_INPUT]" : scrubPiiText(val).slice(0, 120);
          }
        } else if (el.isContentEditable) {
          valuePreview = sanitizedText;
        } else if (tag === "select" && el.selectedIndex >= 0) {
          const opt = el.options[el.selectedIndex];
          if (opt) {
            valuePreview = sensitive
              ? "[REDACTED_INPUT]"
              : scrubPiiText(opt.textContent || "").trim().slice(0, 120);
          }
        }

        const box = clampBox(shiftedRect, vw, vh);
        const visibleInViewport = isInViewport(shiftedRect, vw, vh);

        elements.push({
          id: agentId,
          tag,
          type: inputType ? scrubPiiText(inputType.toLowerCase()) : null,
          role: role ? scrubPiiText(role.toLowerCase()) : null,
          form_id: forms.get(el.form) || null,
          ...(tag === "select" && !sensitive ? {
            options: Array.from(el.options)
              .filter(option => !option.matches(":disabled") && !option.hidden)
              .slice(0, 40).map(option => scrubPiiText(option.label.trim()).slice(0, 80))
          } : {}),
          is_result: !el.closest('nav,header,footer,aside,[role="navigation"],[role="banner"]') &&
            Boolean(el.closest('article,main li,main tr,h2,h3,h4,[role="listitem"],[role="article"],[role="heading"]') ||
              el.querySelector('h2,h3,h4,[role="heading"]')),
          rel: el.relList?.contains("next") ? "next" : el.relList?.contains("prev") ? "prev" : null,
          label: sanitizedLabel,
          text: sanitizedText,
          placeholder: sanitizedPlaceholder,
          value_preview: valuePreview,
          bbox: box,
          visible: visibleInViewport,
          enabled: !el.matches(":disabled") && !el.readOnly && !el.closest('[inert],[aria-disabled="true"]'),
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

      // Scan a block at a time so a number split across inline spans is still masked.
      const doc = root.ownerDocument || root;
      const walker = doc.createTreeWalker(root.body || root, NodeFilter.SHOW_TEXT);
      let block = null;
      let content = "";
      let fragments = [];

      function maskText(node, start, end, reason) {
        const range = doc.createRange();
        range.setStart(node, start);
        range.setEnd(node, end);
        for (const rect of range.getClientRects()) {
          const shifted = {
            left: rect.left + offsetX, right: rect.right + offsetX,
            top: rect.top + offsetY, bottom: rect.bottom + offsetY,
            width: rect.width, height: rect.height
          };
          if (isInViewport(shifted, vw, vh)) {
            addPiiRegion({ source: "dom", reason, score: 1, element_id: null, box: clampBox(shifted, vw, vh) });
          }
        }
      }

      function flushBlock() {
        for (const { regex, reason } of PII_TEXT_PATTERNS) {
          regex.lastIndex = 0;
          for (const match of content.matchAll(regex)) {
            for (const { node, offset } of fragments) {
              const start = Math.max(0, match.index - offset);
              const end = Math.min(node.length, match.index + match[0].length - offset);
              if (start < end) maskText(node, start, end, reason);
            }
          }
        }
        if (root === document && content.trim()) summary.push(scrubPiiText(content));
        fragments = [];
        content = "";
      }

      let node;
      while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (parent?.closest("script,style,noscript,template,textarea,select")) continue;
        if (parent && (!parent.checkVisibility({ visibilityProperty: true }) &&
            doc.defaultView.getComputedStyle(parent).display !== "contents")) continue;
        const container = parent?.closest("p,div,section,article,li,dt,dd,td,th,form,h1,h2,h3,h4,main,body");
        if (container !== block) flushBlock();
        block = container;
        if (parent?.closest(PRIVATE)) {
          maskText(node, 0, node.length, "explicit_pii_text");
          content += "[REDACTED_PII]";
        } else {
          fragments.push({ node, offset: content.length });
          content += node.nodeValue;
        }
      }
      flushBlock();

      // 3. Recurse into shadow roots and accessible same-origin iframes
      const allNodes = root.querySelectorAll("*");

      for (const node of allNodes) {
        if (node.shadowRoot) {
          walkRoot(node.shadowRoot, offsetX, offsetY, true, inIframe);
        }
        if (node.tagName === "IFRAME") {
          const rect = node.getBoundingClientRect();
          if (node.contentDocument) {
            walkRoot(node.contentDocument, offsetX + rect.left + node.clientLeft,
              offsetY + rect.top + node.clientTop, inShadowDom, true);
          } else {
            addPiiRegion({
              source: "dom", reason: "unreadable_frame", score: 1, element_id: null,
              box: clampBox({ left: rect.left + offsetX, top: rect.top + offsetY,
                right: rect.right + offsetX, bottom: rect.bottom + offsetY }, vw, vh)
            });
          }
        }
      }
    }

    walkRoot(document, 0, 0, false, false);

    const sanitizedSummary = scrubPiiText(summary.join(" ").replace(/\s+/g, " ").trim()).slice(0, 600);

    const domMs = Math.round((performance.now() - t0) * 100) / 100;

    return {
      documentId, snapshot,
      page: {
        url: scrubPiiText(window.location.origin),
        title: scrubPiiText(document.title),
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
        device_pixel_ratio: dpr,
        scale: window.visualViewport?.scale ?? 1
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