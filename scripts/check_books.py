#!/usr/bin/env python3
"""Check whether cited books and monographs actually exist.

Books are the blind spot in citation checking. Crossref and PubMed barely carry
them, so a bibliography's books come back "not found" no matter how famous they
are -- and a checker that treats that as evidence will call Bronfenbrenner's
"The ecology of human development" a fabrication. This script closes that gap by
querying catalogues that do hold books.

Sources, in the order tried:
    Open Library  -- the Internet Archive's catalogue. Broad, keyless, reliable.
    Crossref      -- filtered to monograph/book/edited-book; holds mostly recent
                     academic books with DOIs.
    Google Books  -- opportunistic only; it rate-limits hard without a key.

Matching is deliberately strict. Open Library returns hundreds of loose hits for
any common phrase, so a hit counts only when the title substantially matches AND
the cited author's surname appears on the record. Edition years drift, so the
year is a supporting signal, never a requirement.

Usage:
    python check_books.py --file references.txt
    python check_books.py "Bronfenbrenner, U. (1979). The ecology of human development. Harvard University Press."
    cat refs.txt | python check_books.py --json

Standard library only. No API key needed.
"""

import argparse
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

UA = "verify-references/1.0 (citation verification)"
OL = "https://openlibrary.org/search.json"
XR = "https://api.crossref.org/works"
GB = "https://www.googleapis.com/books/v1/volumes"

# Bronfenbrenner 1979 -- in every catalogue worth querying. If a source cannot
# find this, the source is broken and its silence proves nothing.
#
# The control carries its full subtitle on purpose. Catalogues hold the short
# form, so this probe exercises the subtitle-mismatch path that a naive title
# comparison fails. A control that is easier than the real queries certifies
# nothing.
CONTROL_TITLE = "The ecology of human development: Experiments by nature and design"
CONTROL_AUTHOR = "Bronfenbrenner"

DASH = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-",
                      "—": "-", "−": "-", "­": "", "​": ""})

# "(3rd ed.)", a university press, a publisher city -- the marks of a book
BOOK_CUES = re.compile(
    r"\(\d+(?:st|nd|rd|th)\s+ed\.\)|\bUniversity Press\b|\bPress\b|\bPublish\w*\b"
    r"|\bRoutledge\b|\bSage\b|\bWiley\b|\bPalgrave\b|\bMacmillan\b|\bPearson\b"
    r"|\bHarper\w*\b|\bPenguin\b|\bElsevier\b|\bBlackwell\b|\bOxford\b|\bCambridge\b",
    re.I,
)
ENTRY = re.compile(r"^(?:[A-Z][\wÀ-ſ'’.\-]+.{0,150}?)\((?:n\.d\.|\d{4}[a-z]?)\)")
# Leading numbering from Word lists and endnotes: "1.", "2)", "[3]", "(4)".
NUMBERING = re.compile(r"^\s*(?:\[\d{1,4}\]|\(\d{1,4}\)|\d{1,4}[.)])\s*")
# Strong book marks: an edition, a university press, "Publishers".
STRONG_BOOK = re.compile(r"\(\d+(?:st|nd|rd|th)\s+ed\.\)|\bUniversity Press\b|\bPublishers?\b|\bEds?\.\)?", re.I)
# Journal marks: "10(2)", "53, 100-120", "Vol. 5", "pp." after a volume.
ARTICLE = re.compile(r"\b\d+\s*\(\s*\d+[^)]*\)|,\s*\d+\s*,\s*e?\d+\s*-\s*e?\d+|\bVol\.?\s*\d", re.I)


def looks_like_book(line):
    """A book cue (publisher, press, edition) and no sign of a journal volume and pages.

    "SAGE Open, 10(2), 1-12" and "Oxford Economic Papers, 53, 100-120" name book
    publishers but are journal articles; sending them to book catalogues only produces a
    NOT IN CATALOGUES row that reads like a problem."""
    line = line.translate(DASH)
    if STRONG_BOOK.search(line):
        return True
    return bool(BOOK_CUES.search(line)) and not ARTICLE.search(line)


# A surname that starts in lower case ("van der Berg, J.", "de Souza, M.", "al-Amin, K.")
# starts a new reference; it does not continue the line before.
PARTICLE = re.compile(r"^(?:van|von|der|den|de|da|das|dos|del|della|di|du|le|la|ter|ten|al|el|bin|ibn)"
                      r"(?:\s+|-)(?:[a-z]+\s+)?[A-Z]")


def join_wrapped(lines):
    """Join a reference that runs over several lines (as text copied from a PDF does) back
    into one line. A line continues the one before it when it starts with a lower-case
    letter or a digit that is not list numbering, or when the line before ends mid-phrase
    (a comma, a hyphen, "and" or "&"). Blank lines always separate references."""
    out = []
    for raw in lines:
        line = raw.strip()
        if not line:
            out.append("")
            continue
        prev = out[-1] if out else ""
        cont = prev and ((re.match(r"[a-z]", line) and not PARTICLE.match(line))
                         or (re.match(r"\d", line) and not NUMBERING.match(line))
                         or re.search(r"(?:[,\-&:]|\band)$", prev))
        if cont:
            out[-1] = prev + ("" if prev.endswith("-") and re.match(r"[a-z]", line) else " ") + line
        else:
            out.append(line)
    return [l for l in out if l]


def fetch(url, tries=4):
    """Returns (data, ok). ok=False means the REQUEST failed -- never 'not found'."""
    for attempt in range(tries):
        req = urllib.request.Request(
            url, headers={"Accept": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8", "replace")), True
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                wait = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait = float(wait)
                except (TypeError, ValueError):
                    wait = 2.0 * (2 ** attempt)
                time.sleep(min(wait, 30.0))
                continue
            return None, False
        except Exception:
            if attempt < tries - 1:
                time.sleep(2.0 * (2 ** attempt))
                continue
            return None, False
    return None, False


def toks(s):
    return set(re.findall(r"[a-z]{4,}", (s or "").lower()))


def overlap(a, b):
    """Symmetric containment, not one-directional coverage.

    Catalogues routinely record the short title while the citation carries the
    full subtitle -- Open Library holds Bronfenbrenner as "The ecology of human
    development", cited as "...: Experiments by nature and design". Measuring
    only what fraction of the CITED title was matched scores that 0.5 and throws
    away a correct hit. Containment in either direction is the right test; the
    shorter side must still carry enough words to mean something.
    """
    ta, tb = toks(a), toks(b)
    if not ta or not tb:
        return 0.0
    common = len(ta & tb)
    scores = [common / len(ta)]
    if len(tb) >= 3:
        scores.append(common / len(tb))
    return max(scores)


def parse(entry):
    """Pull surname, year, title and publisher out of an APA-ish book citation."""
    e = entry.translate(DASH).strip()
    surname = re.match(r"^([A-Z][\wÀ-ſ'’\-]+)", e)
    year = re.search(r"\((n\.d\.|\d{4})[a-z]?\)", e)
    after = e[year.end():].lstrip(". ") if year else e
    # title runs to the first sentence break followed by a capital
    title = re.split(r"(?<=[a-z\)\]])\.\s+(?=[A-Z])", after)[0]
    title = re.sub(r"\s*\(\d+(?:st|nd|rd|th)\s+ed\.\)\s*", " ", title)
    pub = ""
    tail = after[len(title):]
    m = re.search(r"(?:^|\.\s*)(?:[A-Z][\w.'\- ]+:\s*)?([A-Z][\w&.'\- ]{3,60}"
                  r"(?:Press|Publishers?|Books|Routledge|Sage|Wiley|Palgrave|Macmillan))", tail)
    if m:
        pub = m.group(1).strip()
    return {
        "surname": surname.group(1) if surname else "",
        "year": None if not year or year.group(1) == "n.d." else int(year.group(1)),
        "title": re.sub(r"\s+", " ", title).strip(" .,"),
        "publisher": pub,
        "raw": e,
    }


def _fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def _match(cited, cand_title, cand_authors, cand_year):
    """Strict: substantial title overlap, plus the surname on the record.

    The surname must be a whole name on the record: "Ade" is not "Adeyemi"."""
    ov = overlap(cited["title"], cand_title)
    if ov < 0.6:
        return None
    sur = _fold(cited["surname"])
    authors = _fold(" ".join(cand_authors or []))
    author_ok = bool(sur) and bool(re.search(r"(?<!\w)" + re.escape(sur) + r"(?!\w)", authors))
    if not author_ok and ov < 0.85:
        return None
    year_note = ""
    if cited["year"] and cand_year:
        gap = abs(cited["year"] - int(cand_year))
        if gap > 3:
            year_note = " (cited %s, catalogue %s -- edition difference?)" % (
                cited["year"], cand_year)
    return {"title": cand_title, "authors": (cand_authors or [])[:3],
            "year": cand_year, "overlap": round(ov, 2),
            "author_matched": author_ok, "note": year_note}


def try_openlibrary(cited):
    q = urllib.parse.quote(cited["title"][:180])
    url = ("%s?q=%s&limit=10&fields=title,author_name,first_publish_year,publisher"
           % (OL, q))
    d, ok = fetch(url)
    time.sleep(0.7)
    if not ok:
        return None, "openlibrary-failed"
    for doc in (d.get("docs") or []):
        m = _match(cited, doc.get("title", ""), doc.get("author_name"),
                   doc.get("first_publish_year"))
        if m:
            m["source"] = "Open Library"
            return m, "ok"
    return False, "ok"


def try_crossref(cited):
    q = urllib.parse.quote(cited["title"][:200])
    url = ("%s?query.bibliographic=%s&filter=type:monograph,type:book,"
           "type:edited-book,type:book-chapter&rows=6" % (XR, q))
    d, ok = fetch(url)
    time.sleep(0.6)
    if not ok:
        return None, "crossref-failed"
    for it in (d.get("message", {}).get("items") or []):
        names = [" ".join(x for x in (a.get("given"), a.get("family")) if x)
                 for a in it.get("author", [])]
        yr = (it.get("issued", {}).get("date-parts") or [[None]])[0][0]
        m = _match(cited, (it.get("title") or [""])[0], names, yr)
        if m:
            m["source"] = "Crossref"
            m["doi"] = it.get("DOI")
            return m, "ok"
    return False, "ok"


def try_googlebooks(cited):
    q = urllib.parse.quote('intitle:"%s"' % cited["title"][:120].replace('"', ""))
    d, ok = fetch("%s?q=%s&maxResults=6" % (GB, q), tries=1)
    time.sleep(0.5)
    if not ok:
        return None, "googlebooks-unavailable"
    for it in (d.get("items") or []):
        v = it.get("volumeInfo", {})
        yr = (v.get("publishedDate") or "")[:4]
        m = _match(cited, v.get("title", ""), v.get("authors"),
                   int(yr) if yr.isdigit() else None)
        if m:
            m["source"] = "Google Books"
            return m, "ok"
    return False, "ok"


def self_test():
    """Check the matcher before trusting it, with no network involved.

    Catalogues hold short titles; citations carry subtitles. If containment
    matching regresses, every book with a subtitle silently becomes a miss --
    so this asserts the exact pair that once broke.
    """
    cited = "The ecology of human development: Experiments by nature and design"
    if overlap(cited, "The ecology of human development") < 0.9:
        return False
    # and it must still reject something genuinely unrelated
    return overlap(cited, "Recovery from childhood sexual trauma") < 0.6


def controls():
    """Which sources are answering right now.

    Liveness only -- deliberately NOT 'can it find a particular book'. Coverage
    differs per source: Crossref holds almost nothing published before DOIs, so
    probing it with a 1979 monograph marks a perfectly healthy source dead and
    silently drops it from every subsequent lookup. The control's job is to tell
    'the API is down' apart from 'the book is not there', nothing more.
    """
    probes = {
        "Open Library": (OL + "?q=" + urllib.parse.quote(CONTROL_AUTHOR) +
                         "&limit=1&fields=title", lambda d: bool(d.get("docs"))),
        "Crossref": (XR + "?filter=type:monograph&rows=1",
                     lambda d: bool((d.get("message") or {}).get("items"))),
        "Google Books": (GB + "?q=" + urllib.parse.quote("intitle:sociology") +
                         "&maxResults=1", lambda d: d.get("totalItems", 0) > 0),
    }
    live = {}
    for name, (url, ok_fn) in probes.items():
        d, ok = fetch(url, tries=2)
        live[name] = bool(ok and d and ok_fn(d))
        time.sleep(0.4)
    return live


def check(cited, live):
    tried, failed = [], []
    for name, fn in (("Open Library", try_openlibrary),
                     ("Crossref", try_crossref),
                     ("Google Books", try_googlebooks)):
        if not live.get(name):
            continue
        tried.append(name)
        res, status = fn(cited)
        if res is None:
            failed.append(name)
            continue
        if res:
            return {"status": "FOUND", "match": res, "searched": tried}
    if not tried or len(failed) == len(tried):
        return {"status": "LOOKUP FAILED", "match": None, "searched": tried}
    return {"status": "NOT IN CATALOGUES", "match": None, "searched": tried}


def coverage_block(rows, title_too_short=0, not_book_like=0, not_parsed=0):
    """The shared coverage block. A reference is decided when a catalogue answered for it
    (FOUND or NOT IN CATALOGUES); undecided when every lookup failed, or its title was too
    short to search for. Entries that do not look like books are not items: they are noted."""
    reasons = {}
    for r in rows:
        if r["res"]["status"] == "LOOKUP FAILED":
            reasons["lookup_failed"] = reasons.get("lookup_failed", 0) + 1
    if title_too_short:
        reasons["title_too_short"] = title_too_short
    items = len(rows) + title_too_short
    undecided = sum(reasons.values())
    notes = ["NOT IN CATALOGUES is a prompt to look, not a verdict"]
    if not_book_like:
        notes.append("%d entr%s did not look like a book and %s not checked (use --all)"
                     % (not_book_like, "y" if not_book_like == 1 else "ies",
                        "was" if not_book_like == 1 else "were"))
    if not_parsed:
        notes.append("%d line%s not in a form this script can read (it needs "
                      "'Author, A. (Year). Title.'), so %s not checked"
                      % (not_parsed, " was" if not_parsed == 1 else "s were",
                         "it was" if not_parsed == 1 else "they were"))
    return {"unit": "references", "items": items, "decided": items - undecided,
            "undecided": undecided, "reasons": dict(sorted(reasons.items())),
            "suppressed": 0, "notes": notes}


def describe_coverage(block):
    text = "decided %d of %d %s" % (block["decided"], block["items"], block["unit"])
    if block["undecided"]:
        why = ", ".join("%s %d" % (k, v) for k, v in
                        sorted(block["reasons"].items(), key=lambda kv: -kv[1]))
        text += "; %d could not be checked (%s)" % (block["undecided"], why)
    return text


def decided_share(block):
    return round(100.0 * block["decided"] / block["items"], 1) if block["items"] else None


def render(rows, live):
    up = [k for k, v in live.items() if v] or ["NONE"]
    print("catalogues answering: " + ", ".join(up))
    down = [k for k, v in live.items() if not v]
    if down:
        print("unavailable this run: " + ", ".join(down))
    print()
    counts = {}
    for r in rows:
        st = r["res"]["status"]
        counts[st] = counts.get(st, 0) + 1
        mark = {"FOUND": "ok  ", "NOT IN CATALOGUES": "MISS",
                "LOOKUP FAILED": "err "}[st]
        c = r["cited"]
        print("%s %s (%s)" % (mark, c["title"][:74], c["year"] or "n.d."))
        m = r["res"]["match"]
        if m:
            who = ", ".join(m["authors"]) or "?"
            print("       %s | %s | %s%s" % (who[:56], m["year"], m["source"], m["note"]))
        elif st == "NOT IN CATALOGUES":
            print("       searched: %s" % ", ".join(r["res"]["searched"]))
    print("\n-- " + ", ".join("%d %s" % (v, k.lower()) for k, v in sorted(counts.items())))
    if counts.get("NOT IN CATALOGUES"):
        print("\nNOT IN CATALOGUES is a prompt to look, not a verdict. Open Library's")
        print("coverage of African, regional and small-press publishing is thin, and")
        print("chapters are often catalogued only under the parent volume. Check the")
        print("publisher's site, WorldCat or a library catalogue before concluding.")
    if counts.get("LOOKUP FAILED"):
        print("\nLOOKUP FAILED means not checked. It is never evidence of anything.")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("refs", nargs="*", help="book citations to check")
    ap.add_argument("--file", help="file of references (books are auto-detected)")
    ap.add_argument("--all", action="store_true",
                    help="check every entry, not just ones that look like books")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--min-coverage", type=float, metavar="PCT",
                    help="exit 3 if fewer than PCT percent of the references were decided")
    args = ap.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    lines = list(args.refs)
    if args.file:
        with open(args.file, encoding="utf-8", errors="replace") as fh:
            lines += fh.read().splitlines()
    if not lines and not sys.stdin.isatty():
        lines += sys.stdin.read().splitlines()

    cands = []
    not_book_like = not_parsed = 0
    for l in join_wrapped(lines):
        l = NUMBERING.sub("", l, count=1).strip()
        if not ENTRY.match(l):
            # Every input line is accounted for: one this script cannot read is counted in
            # the coverage notes rather than silently dropped. Headings ("References") and
            # very short lines are not references.
            if len(l) >= 30:
                not_parsed += 1
            continue
        if args.all or looks_like_book(l):
            cands.append(l)
        else:
            not_book_like += 1
    if not cands:
        extra = (" %d line%s not in the 'Author, A. (Year). Title.' form this script reads."
                 % (not_parsed, " was" if not_parsed == 1 else "s were")) if not_parsed else ""
        sys.exit("No book-like references found. Pass --all to check every entry." + extra)

    if not self_test():
        sys.exit("Matcher self-test failed -- title matching is broken. Aborting "
                 "rather than reporting false absences.")
    live = controls()
    if not any(live.values()):
        sys.exit("Every book catalogue failed its control query. Aborting rather "
                 "than reporting false absences.")

    rows = []
    title_too_short = 0
    for raw in cands:
        cited = parse(raw)
        if len(cited["title"]) < 8:
            title_too_short += 1
            continue
        rows.append({"cited": cited, "res": check(cited, live)})

    block = coverage_block(rows, title_too_short, not_book_like, not_parsed)
    if args.json:
        json.dump({"sources_live": live, "coverage": block, "results": rows}, sys.stdout,
                  indent=2, ensure_ascii=False)
        print()
        print("coverage: " + describe_coverage(block), file=sys.stderr)
    else:
        render(rows, live)
        print("\nCoverage: " + describe_coverage(block))
        for note in block["notes"]:
            print("  note: " + note)
    share = decided_share(block)
    if args.min_coverage is not None and (share is None or share < args.min_coverage):
        print("Coverage is below --min-coverage %g." % args.min_coverage, file=sys.stderr)
        sys.exit(3)
    sys.exit(0)


if __name__ == "__main__":
    main()
