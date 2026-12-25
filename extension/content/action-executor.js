(() => {
  if (window.__PRIVACY_ACTION_EXECUTOR_LOADED__) {
    return;
  }
  window.__PRIVACY_ACTION_EXECUTOR_LOADED__ = true;

  function flashHighlight(el) {
    if (!el || !el.style) return;
    const prevOutline = el.style.outline;
    const prevTransition = el.style.transition;
    el.style.transition = "outline 0.15s ease";
    el.style.outline = "3px solid #10b981";
    setTimeout(() => {
      el.style.outline = prevOutline;
      el.style.transition = prevTransition;
    }, 650);
  }

  function setNativeValue(el, value) {
    const doc = el.ownerDocument;
    const win = doc.defaultView || window;
    const proto =
      el.tagName.toLowerCase() === "textarea"
        ? win.HTMLTextAreaElement.prototype
        : win.HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && typeof descriptor.set === "function") {
      descriptor.set.call(el, value);
    } else {
      el.value = value;
    }
  }

  async function settle(ms = 180) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function executeAction(command, snapshot) {
    const t0 = performance.now();
    const { action, target_id, value, scroll_direction, scroll_amount, key } = command;

    if (action === "done") {
      return {
        ok: true,
        status: "done",
        execute_ms: Math.round((performance.now() - t0) * 100) / 100
      };
    }

    if (action === "scroll") {
      const amount = Number(scroll_amount || 500);
      const dir = scroll_direction || "down";
      if (dir === "top") {
        window.scrollTo({ top: 0, behavior: "smooth" });
      } else if (dir === "bottom") {
        window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
      } else if (dir === "up") {
        window.scrollBy({ top: -amount, behavior: "smooth" });
      } else {
        window.scrollBy({ top: amount, behavior: "smooth" });
      }
      await settle(260);
      return {
        ok: true,
        status: "scrolled",
        execute_ms: Math.round((performance.now() - t0) * 100) / 100
      };
    }

    if (action === "press_key" && !target_id) {
      if (!["Escape", "PageDown", "PageUp", "Tab"].includes(key)) {
        throw new Error("This key requires a target.");
      }
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
      return { ok: true, status: "key_pressed", execute_ms: performance.now() - t0 };
    }

    const el = globalThis.resolveAgentTarget(target_id, snapshot);
    if (!el) {
      throw new Error(`Target element '${target_id}' is no longer present in the DOM.`);
    }

    el.scrollIntoView({ behavior: "instant", block: "nearest", inline: "nearest" });
    await settle(160);
    globalThis.resolveAgentTarget(target_id, snapshot);

    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    if (
      rect.width <= 0 ||
      rect.height <= 0 ||
      style.display === "none" ||
      style.visibility === "hidden"
    ) {
      throw new Error(`Target element '${target_id}' is hidden or zero-sized.`);
    }
    if (!el.isConnected || el.matches(":disabled") || el.readOnly || el.closest('[inert],[aria-disabled="true"]')) {
      throw new Error(`Target element '${target_id}' is disabled.`);
    }

    flashHighlight(el);

    if (action === "press_key") {
      el.focus({ preventScroll: true });
      const init = { key, code: key, bubbles: true, cancelable: true };
      const proceed = el.dispatchEvent(new KeyboardEvent("keydown", init)) &&
        el.dispatchEvent(new KeyboardEvent("keypress", init));
      el.dispatchEvent(new KeyboardEvent("keyup", init));
      if (proceed && key === "Enter" && el.form) el.form.requestSubmit();
    } else if (action === "click") {
      if (typeof el.focus === "function") el.focus({ preventScroll: true });
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const mouseInit = { bubbles: true, cancelable: true, clientX: cx, clientY: cy };
      el.dispatchEvent(new PointerEvent("pointerdown", mouseInit));
      el.dispatchEvent(new MouseEvent("mousedown", mouseInit));
      el.dispatchEvent(new PointerEvent("pointerup", mouseInit));
      el.dispatchEvent(new MouseEvent("mouseup", mouseInit));
      el.click();
    } else if (action === "type") {
      const textValue = String(value ?? "");
      if (typeof el.focus === "function") el.focus({ preventScroll: true });
      if (el.isContentEditable) {
        el.textContent = textValue;
      } else {
        setNativeValue(el, textValue);
      }
      el.dispatchEvent(new InputEvent("input", { bubbles: true, data: textValue, inputType: "insertText" }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else if (action === "select") {
      const desired = String(value ?? "").trim().toLowerCase();
      if (el.tagName.toLowerCase() !== "select") {
        throw new Error(`Element '${target_id}' is <${el.tagName.toLowerCase()}>, not <select>.`);
      }
      const options = Array.from(el.options);
      const matches = options.filter(opt => !opt.matches(":disabled") &&
        (opt.value.toLowerCase() === desired || opt.label.trim().toLowerCase() === desired));
      if (matches.length !== 1) {
        throw new Error(`No matching option '${value}' found in <select> '${target_id}'.`);
      }
      el.selectedIndex = matches[0].index;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      throw new Error(`Unsupported action '${action}'.`);
    }

    // A navigation may destroy this document immediately after dispatch.
    return {
      ok: true,
      status: "executed",
      execute_ms: Math.round((performance.now() - t0) * 100) / 100
    };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "EXECUTE_UI_ACTION") {
      executeAction(message.command, message.snapshot)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
      return true;
    }
    return false;
  });
})();
