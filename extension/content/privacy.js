// Loaded in the isolated content world, side panel and module service worker.
// Keep the server patterns in app/privacy.py covered by the same examples.
(() => {
  const patterns = [
    { reason: "pii_email", regex: /[\w.%+-]+@[\w.-]+\.[a-z]{2,}/gi },
    { reason: "pii_upi", regex: /[\w.+-]+@[a-z][\w-]*/gi },
    { reason: "pii_pan", regex: /(?<![a-z0-9])[a-z]{5}\d{4}[a-z](?![a-z0-9])/gi },
    { reason: "pii_credit_card", regex: /(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)/g },
    { reason: "pii_mobile", regex: /(?<!\d)(?:(?:\+?91|0)[\s.-]?)?[6-9]\d{4}[\s.-]?\d{5}(?!\d)/g },
    { reason: "pii_aadhaar", regex: /(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)/g },
    { reason: "pii_ssn", regex: /(?<!\d)\d{3}[-\s]\d{2}[-\s]\d{4}(?!\d)/g },
    { reason: "pii_phone", regex: /(?:\+?\d{1,3}[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)/g }
  ];

  function scrub(text) {
    let result = String(text ?? "");
    for (const { regex } of patterns) result = result.replace(regex, "[REDACTED_PII]");
    return result;
  }

  globalThis.agentPrivacy = { patterns, scrub };
})();
