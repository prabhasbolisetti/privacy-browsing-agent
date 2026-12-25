// Splits one message into tasks that run in order, and recognizes "go to example.com".
// No DOM or chrome.* calls, so it can be unit tested in Node.
(() => {
  const MAX_TASKS = 10;
  const VERB = "(?:go (?:to|back)|open|visit|navigate to|search|find|look up|click|press|fill|set|type|enter|select|choose|scroll|show)";
  const SPLIT = new RegExp(
    String.raw`\s*(?:[\n;]+|[.,](?=\s))\s*(?:and\s+)?(?:then\s+)?(?=${VERB}\s)|\s+(?:and\s+then|and|then)\s+(?=${VERB}\s)|\s*\n+\s*`, "gi");
  // A condition applies to what follows it. Splitting would silently drop it.
  const CONDITIONAL = /\b(?:if|unless|until|except|otherwise|when|while|without|not|don['’]t|never)\b/i;
  const RESULT = /^(?:open|click|select) (?:on )?(?:the )?(?:first|second|third|1st|2nd|3rd) (?:search )?(?:result|item|product|article|link)$/i;
  const SEARCH = /^(?:search|find|look up) /i;
  const NAVIGATE = /^(?:go to|open|visit|navigate to)\s+(?:the\s+)?(?:(?:web)?site\s+)?(https?:\/\/\S+|(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:\/\S*)?)$/i;
  const FILE = /^[^/]+\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|zip|png|jpe?g|html?|json|js)$/i;

  const tidy = text => text.replace(/^\s*(?:\d+[.)]|[-*•])\s+/, "").replace(/^(?:and\s+)?then\s+/i, "")
    .replace(/\s+/g, " ").trim().replace(/[.,;]+$/, "");

  function splitTasks(message) {
    const text = String(message || "").trim();
    if (CONDITIONAL.test(text)) return [text];
    // Quoted text is a value to type, so hide it from the splitter.
    const quotes = [];
    const hidden = text.replace(/"[^"\n]*"|“[^”\n]*”/g, quote => `\u0000${quotes.push(quote) - 1}\u0000`)
      .replace(/(^|\n)\s*(?:\d+[.)]|[-*•])\s+/g, "$1");
    const parts = hidden.split(SPLIT).map(tidy).filter(Boolean)
      .map(part => part.replace(/\u0000(\d+)\u0000/g, (_, index) => quotes[index]));
    const tasks = [];
    for (const part of parts) {
      const previous = tasks.at(-1);
      // The planner uses the search words to recognize results, so keep this pair together.
      if (previous && RESULT.test(part) && SEARCH.test(previous) && !/ and open /i.test(previous)) {
        tasks[tasks.length - 1] = `${previous} and ${part[0].toLowerCase()}${part.slice(1)}`;
      } else {
        tasks.push(part);
      }
    }
    if (tasks.length > MAX_TASKS) throw new Error(`Use at most ${MAX_TASKS} tasks in one message.`);
    return tasks.length ? tasks : [text];
  }

  /** The address in "go to example.com", or null. Only addresses the user typed are opened. */
  function navigationUrl(task) {
    const target = NAVIGATE.exec(task)?.[1];
    if (!target || FILE.test(target)) return null;
    try {
      const url = new URL(/^https?:/i.test(target) ? target : `https://${target}`);
      return url.username || url.password ? null : url.href;
    } catch (_) {
      return null;
    }
  }

  globalThis.agentTasks = { splitTasks, navigationUrl };
})();
