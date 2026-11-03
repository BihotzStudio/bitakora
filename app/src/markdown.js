import { marked } from 'marked';
import DOMPurify from 'dompurify';

/**
 * Markdown -> HTML that is safe to inject. The text comes from the local model, Obsidian edits and calendar
 * titles, so it is untrusted: scripts, event handlers and odd link protocols are stripped.
 */
export function renderMarkdown(md, opts) {
  return DOMPurify.sanitize(marked.parse(md || '', opts), {
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|obsidian:|#)/i,
  });
}
