(() => {
  if (window.__PRIVACY_ACTION_EXECUTOR_LOADED__) {
    return;
  }
  window.__PRIVACY_ACTION_EXECUTOR_LOADED__ = true;

  function findAgentElement(targetId) {
    if (!targetId) return null;
    const selector = `[data-agent-id="${CSS.escape(targetId)}"]`;

    function searchRoot(root) {
      if (!root) return null;
      const direct = root.querySelector(selector);
      if (direct) return direct;

      const all = root.querySelectorAll("*");
      for (const node of all) {
        if (node.shadowRoot) {
          const foundInShadow = searchRoot(node.shadowRoot);
          if (foundInShadow) return foundInShadow;
        }
        if (node.tagName === "IFRAME") {
          try {
            const frameDoc = node.contentDocument;
            if (frameDoc) {
              const foundInFrame = searchRoot(frameDoc);
              if (foundInFrame) return foundInFrame;
            }
          } catch (_) {
            // Cross-origin iframe
          }
        }
      }
      return null;
    }

    return searchRoot(document);
  }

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

  async function executeAction(command) {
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

    if (action === "press_key") {
      const target = document.activeElement || document.body;
      const keyName = key || "Enter";
      const init = { key: keyName, code: keyName, bubbles: true, cancelable: true };
      target.dispatchEvent(new KeyboardEvent("keydown", init));
      target.dispatchEvent(new KeyboardEvent("keypress", init));
      target.dispatchEvent(new KeyboardEvent("keyup", init));
      if (keyName === "Enter" && target.form && typeof target.form.requestSubmit === "function") {
        try {
          target.form.requestSubmit();
        } catch (_) {
          // ignore if already handled or invalid
        }
      }
      await settle(200);
      return {
        ok: true,
        status: "key_pressed",
        execute_ms: Math.round((performance.now() - t0) * 100) / 100
      };
    }

    const el = findAgentElement(target_id);
    if (!el) {
      throw new Error(`Target element '${target_id}' is no longer present in the DOM.`);
    }

    el.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
    await settle(160);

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
    if (el.disabled || el.getAttribute("aria-disabled") === "true") {
      throw new Error(`Target element '${target_id}' is disabled.`);
    }

    flashHighlight(el);

    if (action === "click") {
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
      const matched =
        options.find((opt) => opt.value.toLowerCase() === desired) ||
        options.find((opt) => (opt.textContent || "").trim().toLowerCase() === desired) ||
        options.find((opt) => (opt.textContent || "").trim().toLowerCase().includes(desired));
      if (!matched) {
        throw new Error(`No matching option '${value}' found in <select> '${target_id}'.`);
      }
      el.value = matched.value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      throw new Error(`Unsupported action '${action}'.`);
    }

    await settle(150);
    return {
      ok: true,
      status: "executed",
      execute_ms: Math.round((performance.now() - t0) * 100) / 100
    };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "EXECUTE_UI_ACTION") {
      executeAction(message.command)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
      return true;
    }
    return false;
  });
})();
