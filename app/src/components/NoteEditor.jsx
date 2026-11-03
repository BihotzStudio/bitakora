import React, { useEffect, useRef } from 'react';
import { EditorContent, useEditor } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import Placeholder from '@tiptap/extension-placeholder';
import TaskList from '@tiptap/extension-task-list';
import TaskItem from '@tiptap/extension-task-item';
import { Markdown } from 'tiptap-markdown';

/** Markdown-backed rich text editor; saves (debounced) through onChange(markdown). */
export default function NoteEditor({ value, onChange, placeholder, editable = true }) {
  const timer = useRef();
  const editor = useEditor({
    extensions: [
      StarterKit.configure({ heading: { levels: [1, 2, 3] } }),
      Placeholder.configure({ placeholder }),
      TaskList,
      TaskItem.configure({ nested: true }),
      Markdown.configure({ html: false, transformPastedText: true, bulletListMarker: '-' }),
    ],
    content: value || '',
    editable,
    autofocus: !value ? 'end' : false,
    onUpdate: ({ editor: ed }) => {
      clearTimeout(timer.current);
      timer.current = setTimeout(() => onChange(ed.storage.markdown.getMarkdown()), 500);
    },
  });

  useEffect(() => () => {
    // Flush pending edits when switching notes.
    if (timer.current && editor) {
      clearTimeout(timer.current);
      onChange(editor.storage.markdown.getMarkdown());
    }
  }, [editor]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { editor?.setEditable(editable); }, [editor, editable]);

  return <EditorContent editor={editor} className="editor" />;
}
