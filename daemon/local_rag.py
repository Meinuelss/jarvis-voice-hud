"""
Fast local file & PDF search engine for J.A.R.V.I.S. 3.0.
Indexes ~/Uni, ~/progetti, and ~/dotfiles on demand with persistent mtime-keyed
pdftotext caching under ~/.cache/jarvis/pdf_text/ (zero heavy ML/vector bloat!).
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

CACHE_DIR = Path.home() / ".cache/jarvis/pdf_text"
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".stfolder", ".stversions", "target", "build", "dist"}
TEXT_EXTS = {".md", ".txt", ".tex", ".py", ".c", ".cpp", ".h", ".hpp", ".java", ".rs", ".js", ".ts", ".sh", ".lua", ".json", ".yaml", ".yml"}
PDF_EXT = ".pdf"

STOPWORDS_IT = {
    "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "del", "dello", "della",
    "dei", "degli", "delle", "a", "al", "allo", "alla", "ai", "agli", "alle", "da", "dal",
    "dalla", "in", "nel", "nello", "nella", "nei", "negli", "nelle", "su", "sul", "sulla",
    "con", "per", "tra", "fra", "che", "chi", "cui", "non", "come", "cosa", "cose", "cos",
    "dove", "quando", "quale", "quali", "quanto", "quanti", "sono", "sei", "siamo", "era",
    "cerca", "trova", "dimmi", "spiegami", "spiega", "parlami", "guarda", "controlla", "leggi",
    "apri", "slide", "slides", "appunti", "file", "pdf", "documento", "documenti", "corso",
    "cartella", "uni", "universita", "università", "mie", "miei", "mio", "mia", "tuo", "sul",
}


EXT_TOKENS = {"pdf", "txt", "md", "tex", "py", "c", "cpp", "java", "rs", "js", "ts", "sh", "lua"}


def _tokenize(query: str) -> tuple[list[str], set[str]]:
    raw = re.findall(r"[a-zàèéìòù0-9]+", query.lower())
    wanted_exts = {f".{t}" for t in raw if t in EXT_TOKENS}
    terms = [t for t in raw if len(t) >= 2 and t not in STOPWORDS_IT and t not in EXT_TOKENS]
    if not terms:
        terms = [t for t in raw if len(t) >= 2 and t not in EXT_TOKENS]
    return terms, wanted_exts


def _extract_pdf_text(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    if st.st_size > 40 * 1024 * 1024:  # Skip huge >40MB PDFs
        return ""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{path}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()
    cache_file = CACHE_DIR / f"{key}.txt"
    if cache_file.exists():
        try:
            return cache_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pass
    try:
        r = subprocess.run(
            ["pdftotext", "-q", str(path), "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        txt = r.stdout.decode("utf-8", errors="ignore")
        try:
            cache_file.write_text(txt, encoding="utf-8")
        except OSError:
            pass
        return txt
    except Exception:
        return ""


def _read_file_text(path: Path) -> str:
    if path.suffix.lower() == PDF_EXT:
        return _extract_pdf_text(path)
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return ""
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _iter_files(roots: list[Path]) -> list[Path]:
    found: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for fn in filenames:
                p = Path(dirpath) / fn
                ext = p.suffix.lower()
                if ext == PDF_EXT or ext in TEXT_EXTS:
                    found.append(p)
    return found


def search_files(query: str, scope: str = "uni", max_results: int = 4) -> dict:
    home = Path.home()
    scope_low = (scope or "uni").strip().lower()
    if scope_low == "progetti":
        roots = [home / "progetti"]
    elif scope_low == "dotfiles":
        roots = [home / "dotfiles"]
    elif scope_low == "all":
        roots = [home / "Uni", home / "progetti", home / "dotfiles"]
    else:
        roots = [home / "Uni"]

    terms, wanted_exts = _tokenize(query)
    if not terms and not wanted_exts:
        return {"query": query, "matches": [], "scanned": 0}

    files = _iter_files(roots)
    phrase = " ".join(terms)
    hits: list[tuple[float, dict]] = []

    def _term_in(term: str, haystack: str) -> bool:
        if len(term) <= 4:
            return bool(re.search(rf"(?<![a-zàèéìòù0-9]){re.escape(term)}(?![a-zàèéìòù0-9])", haystack))
        return term in haystack

    for p in files:
        rel = str(p.relative_to(home))
        rel_low = rel.lower()
        ext = p.suffix.lower()
        name_hits = sum(1 for t in terms if _term_in(t, rel_low))
        ext_boost = 10.0 if (wanted_exts and ext in wanted_exts) else 0.0
        path_boost = name_hits * 14.0 + (20.0 if (terms and name_hits == len(terms)) else 0.0) + ext_boost

        txt = _read_file_text(p)
        if not txt:
            if name_hits > 0:
                hits.append((path_boost, {"path": str(p), "rel": rel, "page": 0, "snippet": "(match nel nome file)"}))
            continue

        # Split PDFs by form-feed page breaks for exact page citation
        pages = txt.split("\x0c") if ext == PDF_EXT else [txt]
        best_page_score = 0.0
        best_page_num = 1
        best_snippet = ""

        for idx, page_txt in enumerate(pages, 1):
            if not page_txt.strip():
                continue
            low = page_txt.lower()
            matched_terms = [t for t in terms if _term_in(t, low)]
            if not matched_terms and name_hits == 0:
                continue
            score = len(matched_terms) * 5.0 + sum(min(5, low.count(t)) for t in matched_terms)
            if len(terms) >= 2 and phrase in low:
                score += 12.0
            score += path_boost
            if "magistrale" in rel_low:
                score += 3.5
            if score > best_page_score:
                best_page_score = score
                best_page_num = idx
                # Return FULL content for compact text/note files (<= 2200 chars) so specs like lab1_2026.txt aren't cut!
                if ext != PDF_EXT and len(page_txt.strip()) <= 2200:
                    best_snippet = page_txt.strip()
                else:
                    anchor = phrase if (len(terms) >= 2 and phrase in low) else (matched_terms[0] if matched_terms else "")
                    pos = low.find(anchor) if anchor else 0
                    start = max(0, pos - 160)
                    end = min(len(page_txt), pos + 440)
                    best_snippet = re.sub(r"\s+", " ", page_txt[start:end]).strip()

        if best_page_score > 0:
            hits.append((best_page_score, {
                "path": str(p),
                "rel": rel,
                "page": best_page_num if ext == PDF_EXT else 0,
                "snippet": best_snippet[:2200],
            }))

    hits.sort(key=lambda x: x[0], reverse=True)
    return {
        "query": query,
        "terms": terms,
        "scanned": len(files),
        "matches": [h[1] for h in hits[:max_results]],
    }
