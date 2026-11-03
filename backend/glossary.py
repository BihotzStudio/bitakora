"""Technical vocabulary that biases Whisper towards correct Spanish/English code-switching,
plus the user's learned corrections ("mercear" -> "mergear") applied to every transcript.

Only trusted sources feed it: the user (Settings, transcript corrections), meeting titles and named voices.
Terms the LLM extracted from transcripts are NOT added: they include Whisper's own mistakes ("Pichate tax"),
and putting those back as hotwords made the mistakes repeat in later meetings.
"""
import re

import config

# Generic engineering vocabulary as it is said in Spanish tech meetings (English terms and Spanglish verbs).
BASE_TERMS = [
    "deploy", "deployar", "desplegar", "pull request", "PR", "merge", "mergear", "mergeado", "branch", "rama", "commit",
    "pushear", "backend", "frontend", "API", "endpoint", "webhook", "bug", "hotfix", "feature", "release", "staging",
    "producción", "preview", "rollback", "pipeline", "CI/CD", "testear", "framework", "refactor", "query", "cache",
    "caché", "purgar", "revalidar", "cache tags", "token", "backlog", "sprint", "roadmap", "dashboard", "Docker",
]
MAX_TERMS = 400


def is_term(t):
    """A glossary entry is a short name (≤3 words), not a phrase or sentence."""
    t = str(t).strip()
    return 1 < len(t) <= 40 and len(t.split()) <= 3 and not re.search(r"[?!¿¡,;:]|\.$", t)


def terms():
    return list(config.get().get("glossary") or [])


def add_terms(new):
    """Merges new terms into the user glossary (case-insensitive, newest kept)."""
    current = terms()
    seen = {t.lower() for t in current}
    added = []
    for t in new or []:
        t = str(t).strip()
        if is_term(t) and t.lower() not in seen:
            seen.add(t.lower())
            added.append(t)
    if added:
        config.update({"glossary": (current + added)[-MAX_TERMS:]})
    return added


def corrections():
    """{wrong phrase (lowercase): right phrase} learned from the user's transcript corrections."""
    return dict(config.get().get("corrections") or {})


def learn_from_edit(before, after):
    """Word-level diff of a corrected transcript line -> short replacement rules + glossary terms.
    Returns the learned (wrong, right) pairs."""
    import difflib
    # Words keep inner dots/dashes (Next.js, x-vercel) but not sentence punctuation.
    tok = lambda s: [w.strip(".-/") for w in re.findall(r"[\wÀ-ÿ'./-]+", s) if w.strip(".-/")]  # noqa: E731
    a, b = tok(before), tok(after)
    learned, terms_ = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [w.lower() for w in a], [w.lower() for w in b]).get_opcodes():
        if op != "replace" or not (1 <= i2 - i1 <= 4 and 1 <= j2 - j1 <= 4):
            continue
        wrong, right = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        if wrong.lower() == right.lower():
            continue
        terms_.append(right)
        # Short single words are risky alone ("Tax" -> "Tags"): anchor them to the unchanged word before.
        if i2 - i1 == 1 and len(wrong) <= 4 and i1 > 0 and j1 > 0 and a[i1 - 1].lower() == b[j1 - 1].lower():
            wrong, right = f"{a[i1 - 1]} {wrong}", f"{b[j1 - 1]} {right}"
        # Only "misheard" fixes become rules (they sound/look alike: merceamos -> mergeamos, Spring -> sprint).
        # A change of meaning (pull request -> purgar, dominio -> endpoint) would rewrite every future correct use.
        if difflib.SequenceMatcher(None, wrong.lower(), right.lower()).ratio() < 0.6:
            continue
        learned.append((wrong, right))
    if learned:
        rules = corrections()
        for wrong, right in learned:
            rules[wrong.lower()] = right
        config.update({"corrections": rules})
    add_terms([t for t in terms_ if is_term(t)])
    return learned


def apply_corrections(text):
    """Applies the user's learned rules (whole words, case-insensitive), longest first."""
    rules = corrections()
    for wrong in sorted(rules, key=len, reverse=True):
        text = re.sub(rf"(?<![\wÀ-ÿ]){re.escape(wrong)}(?![\wÀ-ÿ])", rules[wrong], text, flags=re.I)
    return text


def _unique(items):
    seen, out = set(), []
    for i in items:
        k = i.lower()
        if i and k not in seen:
            seen.add(k)
            out.append(i)
    return out


def whisper_prompt(title, attendees, previous=""):
    """Whisper keeps only the last ~224 tokens of the prompt, so the recent text goes last."""
    words = _unique([*attendees, *reversed(terms()), *BASE_TERMS])
    head = f"Reunión técnica: {title}. Hablamos en español usando términos en inglés como "
    budget = 560 - len(head)
    picked, used = [], 0
    for w in words:
        if used + len(w) + 2 > budget:
            break
        picked.append(w)
        used += len(w) + 2
    prompt = head + ", ".join(picked) + "."
    if previous:
        prompt += " " + previous[-220:]
    return prompt
