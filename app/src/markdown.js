import { marked } from 'marked';
import DOMPurify from 'dompurify';

// The only inputs Markdown produces are task-list checkboxes. DOMPurify drops their `type`, which turned the
// "Próximos pasos" checkboxes into empty text boxes: every input that survives is made a checkbox again.
DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'INPUT') node.setAttribute('type', 'checkbox');
});

/**
 * Markdown -> HTML that is safe to inject. The text comes from the local model, Obsidian edits and calendar
 * titles, so it is untrusted: scripts, event handlers and odd link protocols are stripped.
 */
export function renderMarkdown(md, opts) {
  return DOMPurify.sanitize(marked.parse(md || '', opts), {
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|obsidian:|#)/i,
    // No images or media: loading one from a URL the model wrote could send meeting text to a web server.
    FORBID_TAGS: ['img', 'svg', 'video', 'audio', 'picture', 'source', 'iframe', 'object', 'embed', 'form', 'style'],
  });
}
