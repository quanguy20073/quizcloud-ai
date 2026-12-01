// Safe HTML escaping + KaTeX math rendering ($...$ and $$...$$)

export function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderLatexSegment(expr, displayMode) {
  if (typeof window !== "undefined" && window.katex) {
    try {
      return window.katex.renderToString(expr.trim(), {
        displayMode,
        throwOnError: false,
        strict: false,
      });
    } catch {
      return `<code>${escapeHtml(expr)}</code>`;
    }
  }
  return `<code>${escapeHtml(expr)}</code>`;
}

/**
 * Safely render user/AI text with optional inline LaTeX ($...$), display LaTeX ($$...$$),
 * inline code (`...`), and **bold**.
 */
export function renderRichText(text) {
  if (!text) return "";
  const raw = String(text);
  const tokens = [];

  // Pull out display math $$...$$ and inline math $...$ before escaping HTML
  let work = raw.replace(/\$\$([\s\S]+?)\$\$/g, (_, expr) => {
    const idx = tokens.push(renderLatexSegment(expr, true)) - 1;
    return `\u0000TOK${idx}\u0000`;
  });

  work = work.replace(/(?<!\\)\$([^$\n]+?)\$/g, (_, expr) => {
    // Avoid turning currency like "$100" into math if it starts with a space or is plain digits only with no math operators
    if (/^\d[\d.,]*$/.test(expr.trim())) {
      return `$${expr}$`;
    }
    const idx = tokens.push(renderLatexSegment(expr, false)) - 1;
    return `\u0000TOK${idx}\u0000`;
  });

  work = escapeHtml(work);

  // Simple inline code & bold
  work = work.replace(/`([^`]+?)`/g, "<code>$1</code>");
  work = work.replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>");
  work = work.replace(/\n/g, "<br/>");

  // Restore rendered KaTeX tokens
  work = work.replace(/\u0000TOK(\d+)\u0000/g, (_, idx) => tokens[Number(idx)] || "");
  return work;
}
