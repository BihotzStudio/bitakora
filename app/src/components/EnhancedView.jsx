import React, { useMemo } from 'react';
import { renderMarkdown } from '../markdown.js';

const words = (s) => (s.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').match(/[a-z0-9]{3,}/g) || []);
const TASK_RE = /^(\s*[-*+]\s+)\[( |x|X)\]/gm;

/** Flips the n-th `- [ ]` / `- [x]` in the markdown. */
export function toggleTask(markdown, n) {
  let i = -1;
  return markdown.replace(TASK_RE, (m, lead, mark) => {
    i += 1;
    return i === n ? `${lead}[${mark === ' ' ? 'x' : ' '}]` : m;
  });
}

/**
 * Renders the AI notes. Like Granola, lines that come from what the user typed are shown in dark ink
 * and everything the model added in grey; "Próximos pasos" becomes a checklist card at the end.
 */
export default function EnhancedView({ markdown, userNotes, streaming, onChange, onAddTodos, onSource }) {
  const editable = !!onChange;
  const canAddTodos = !!onAddTodos;
  const canSource = !!onSource && !streaming;
  const html = useMemo(() => {
    const raw = renderMarkdown(markdown, { breaks: false, gfm: true });
    const doc = new DOMParser().parseFromString(`<div>${raw}</div>`, 'text/html');
    const root = doc.body.firstChild;

    const userLines = (userNotes || '').split('\n').map(words).filter((w) => w.length > 0);
    if (userLines.length) {
      root.querySelectorAll('li, p, h3, h2').forEach((el) => {
        const own = el.cloneNode(true);
        own.querySelectorAll('ul, ol').forEach((n) => n.remove());
        const w = new Set(words(own.textContent));
        if (!w.size) return;
        const mine = userLines.some((ul) => ul.filter((x) => w.has(x)).length / ul.length >= 0.6);
        if (mine) el.classList.add('mine');
      });
    }

    // [mm:ss] source marks: a small link to that moment of the transcript (or hidden without one to open).
    const walker = doc.createTreeWalker(root, 4);
    const marks = [];
    while (walker.nextNode()) if (/\[\d{1,3}:\d{2}\]/.test(walker.currentNode.nodeValue)) marks.push(walker.currentNode);
    marks.forEach((node) => {
      const frag = doc.createDocumentFragment();
      node.nodeValue.split(/( ?\[\d{1,3}:\d{2}\])/).forEach((part) => {
        const m = part.match(/\[(\d{1,3}):(\d{2})\]/);
        if (!m) { if (part) frag.appendChild(doc.createTextNode(part)); return; }
        if (!canSource) return;
        const b = doc.createElement('button');
        b.className = 'src-link';
        b.setAttribute('data-src', String(Number(m[1]) * 60 + Number(m[2])));
        b.title = `Ver en la transcripción (${m[1]}:${m[2]})`;
        b.textContent = `${m[1]}:${m[2]}`;
        frag.appendChild(b);
      });
      node.replaceWith(frag);
    });

    root.querySelectorAll('input[type="checkbox"]').forEach((cb, i) => {
      cb.setAttribute('data-task', String(i));
      if (!streaming && editable) cb.removeAttribute('disabled');
      cb.closest('li')?.classList.add('task', ...(cb.hasAttribute('checked') ? ['done'] : []));
    });

    // Wrap the "Próximos pasos" heading and everything after it in a card.
    const heading = [...root.querySelectorAll('h2, h3')].find((h) => /^pr[oó]ximos pasos/i.test(h.textContent.trim()));
    if (heading) {
      const card = doc.createElement('section');
      card.className = 'next-steps';
      heading.before(card);
      while (card.nextSibling) card.appendChild(card.nextSibling);
      // "+ Hoy" on each pending step, and "Añadir todos a Hoy" in the header: copy them to the day's TODO.
      if (canAddTodos && !streaming) {
        const pending = [...card.querySelectorAll('li.task:not(.done)')];
        pending.forEach((li) => {
          const b = doc.createElement('button');
          b.className = 'todo-add';
          b.setAttribute('data-todo-add', '1');
          b.title = 'Añadir a mi TODO de Hoy';
          b.textContent = '+ Hoy';
          li.appendChild(b);
        });
        if (pending.length) {
          const all = doc.createElement('button');
          all.className = 'todo-add-all';
          all.setAttribute('data-todo-add-all', '1');
          all.textContent = 'Añadir todos a Hoy';
          heading.appendChild(all);
        }
      }
    }
    return root.innerHTML;
  }, [markdown, userNotes, streaming, editable, canAddTodos, canSource]);

  // Task text as shown (bold names and code rendered as plain text), without the "+ Hoy" button.
  const taskText = (li) => {
    const c = li.cloneNode(true);
    c.querySelectorAll('button, input').forEach((n) => n.remove());
    return c.textContent.replace(/\s+/g, ' ').trim();
  };

  const onClick = (e) => {
    const src = e.target.closest?.('[data-src]');
    if (src) { onSource(Number(src.getAttribute('data-src'))); return; }
    if (e.target.closest?.('[data-todo-add]')) {
      onAddTodos([taskText(e.target.closest('li'))]);
      return;
    }
    if (e.target.closest?.('[data-todo-add-all]')) {
      const card = e.target.closest('.next-steps');
      onAddTodos([...card.querySelectorAll('li.task:not(.done)')].map(taskText));
      return;
    }
    const idx = e.target.getAttribute?.('data-task');
    if (idx == null || !onChange) return;
    e.preventDefault();
    onChange(toggleTask(markdown, Number(idx)));
  };

  return (
    <div
      className={`enhanced ${streaming ? 'streaming' : ''}`}
      onClick={onClick}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
