#!/usr/bin/env python3
"""Batch-check DOIs for existence and pull back their real metadata.

An unregistered DOI is the strongest single signal that a citation was invented.
A DOI counts as unregistered only when Crossref, DataCite and doi.org itself (which
knows every registration agency) all say it does not exist.
A registered one is only the start of the check -- compare the metadata printed
here against what the citation claims, because a real DOI attached to the wrong
title is a common fabrication pattern.

Usage:
    python check_dois.py 10.1038/nature12373 10.1016/j.cell.2020.01.001
    python check_dois.py --file refs.txt
    cat bibliography.txt | python check_dois.py          # scrapes DOIs out of prose
    python check_dois.py --file refs.txt --json > out.json

Options:
    --email ADDR   identify yourself to Crossref's polite pool (faster, optional)
    --json         machine-readable output
    --delay SECS   pause between requests (default 0.2)

Standard library only. No API key needed.
"""

import argparse
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# A DOI suffix may hold almost any printable character: SICI DOIs carry "<" and ">"
# (10.1002/(SICI)1097-4636(199707)36:1<1::AID-JBM1>3.0.CO;2-T) and Ecological Society
# DOIs carry "[" and "]". So the suffix runs to whitespace, a comma, a quote mark or a URL
# query, and brackets that belong to the surrounding prose are trimmed afterwards.
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s,\"\u201c\u201d\u2018\u2019\u00ab\u00bb?#]+", re.IGNORECASE)
TRAILING_JUNK = ".,;:'"
PAIRS = {")": "(", "]": "[", ">": "<", "}": "{"}

# A DOI broken over a line ends in "-", "." or "/" at the end of the line. The next line
# continues it unless it starts a new reference ("2. Smith, J." or "Smith, J.").
WRAPPED = re.compile(r"(10\.\d{4,9}/\S*?[-./])[ \t]*\r?\n[ \t]*(?=(\S+))")
NEW_ENTRY = re.compile(r"^(?:\[?\d{1,4}[.)\]]|[A-Z][\w'\u2019\-]*,)$|^[A-Z][a-z]+$")
PERCENT_DOI = re.compile(r"10\.\d{4,9}%2[Ff]\S+")

# Word autocorrects hyphens inside DOIs into en dashes, so a pasted or extracted
# reference list routinely contains "10.1007/978-3-031-34688-0" with one or more of
# those hyphens replaced. Left alone the DOI is truncated at the first non-ASCII
# dash, 404s, and gets reported as fabricated -- a false accusation against a real
# citation, which is the worst thing this tool can do. Soft hyphens (inserted by
# hyphenation) are deleted rather than replaced.
DASH_FIX = str.maketrans({
    "‐": "-", "‑": "-", "‒": "-", "–": "-",
    "—": "-", "―": "-", "−": "-", "﹣": "-", "－": "-",
    "­": "", "​": "",
})
UA = "verify-references/1.0 (https://github.com/; citation verification)"


def _trim(doi):
    """Drop punctuation and unbalanced closing brackets that belong to the prose around a DOI."""
    if "</" in doi:  # the DOI was the text of an HTML link
        doi = doi[: doi.index("</")]
    while doi:
        last = doi[-1]
        if last in TRAILING_JUNK:
            doi = doi[:-1]
        elif last in PAIRS and doi.count(PAIRS[last]) < doi.count(last):
            doi = doi[:-1]
        else:
            break
    return doi


def _unwrap(text):
    """Rejoin DOIs broken over a line. Returns the text and, for each rejoined DOI, the
    character the break followed, so a lookup miss can be reported as a likely copy slip."""
    joins = []

    def join(m):
        head, nxt = m.group(1), m.group(2)
        if NEW_ENTRY.match(nxt.rstrip(".")) or NEW_ENTRY.match(nxt):
            return m.group(0)
        joins.append(head)
        return head

    return WRAPPED.sub(join, text), joins


def extract(text):
    """Pull DOIs out of arbitrary text, de-duplicated, order preserved.

    Each item is {"doi", "wrapped"}: wrapped is None for an ordinary DOI, "joined" (with
    "break" the character the line ended on) for one rejoined across a line break, and "cut"
    for one that ends at a line break in "-" or "." and could not be rejoined."""
    text = text.translate(DASH_FIX)
    text = PERCENT_DOI.sub(lambda m: urllib.parse.unquote(m.group(0)), text)
    text, joins = _unwrap(text)
    seen, out = set(), []
    for m in DOI_RE.finditer(text):
        raw = m.group(0)
        if re.search(r"%[0-9A-Fa-f]{2}", raw):
            raw = urllib.parse.unquote(raw)
        doi = _trim(raw)
        key = doi.lower()
        if key in seen or "/" not in doi or doi.endswith("/"):
            continue
        seen.add(key)
        item = {"doi": doi, "wrapped": None}
        joined = [h for h in joins if doi.startswith(h) and len(doi) > len(h)]
        if joined:
            item.update(wrapped="joined", head=joined[0])
        elif raw[-1:] in "-." and text[m.end():m.end() + 2].lstrip(" \t")[:1] in ("\n", "\r"):
            item["wrapped"] = "cut"
        out.append(item)
    return out


def extract_dois(text):
    """Pull DOIs out of arbitrary text, de-duplicated, order preserved."""
    return [item["doi"] for item in extract(text)]


def fetch(url, accept="application/json", tries=4):
    """GET with backoff on rate limits and server errors.

    Crucial for this tool: a 429 must never reach the caller looking like a
    "not found". Rate limits arrive exactly when a large bibliography is being
    checked, which is precisely when a wrong verdict does the most damage.
    """
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": UA})
    last = None
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                wait = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait = float(wait)
                except (TypeError, ValueError):
                    wait = 2.0 * (2 ** attempt)
                time.sleep(min(wait, 30.0))
                last = e.code
                continue
            return e.code, None
        except urllib.error.URLError as e:
            last = str(e.reason)
            if attempt < tries - 1:
                time.sleep(2.0 * (2 ** attempt))
                continue
            return None, {"error": last}
        except json.JSONDecodeError:
            return None, {"error": "response was not JSON"}
    return (last if isinstance(last, int) else None), None


def from_crossref(doi, email=None):
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    if email:
        url += "?mailto=" + urllib.parse.quote(email)
    status, body = fetch(url)
    if status != 200 or not body:
        return status, None
    m = body.get("message", {})
    authors = [
        " ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name", "")
        for a in m.get("author", [])
    ]
    # Crossref serves titles HTML-escaped ("Computers &amp; Education") and sometimes
    # wrapped in JATS markup; neither belongs in a terminal comparison.
    def clean(v):
        return re.sub(r"<[^>]+>", "", html.unescape(v)) if isinstance(v, str) else v
    issued = m.get("issued", {}).get("date-parts", [[None]])[0]
    return status, {
        "registrant": "Crossref",
        "title": clean((m.get("title") or [""])[0]),
        "authors": [clean(a) for a in authors],
        "year": issued[0] if issued else None,
        "container": clean((m.get("container-title") or [""])[0]),
        "volume": m.get("volume"),
        "issue": m.get("issue"),
        "pages": m.get("page"),
        "type": m.get("type"),
        "url": m.get("URL"),
    }


def from_datacite(doi):
    """Crossref does not register datasets, software, or many theses."""
    url = "https://api.datacite.org/dois/" + urllib.parse.quote(doi, safe="")
    status, body = fetch(url)
    if status != 200 or not body:
        return status, None
    a = body.get("data", {}).get("attributes", {})
    titles = a.get("titles") or [{}]
    return status, {
        "registrant": "DataCite",
        "title": titles[0].get("title", ""),
        "authors": [c.get("name", "") for c in a.get("creators", [])],
        "year": a.get("publicationYear"),
        "container": (a.get("publisher") or ""),
        "volume": None,
        "issue": None,
        "pages": None,
        "type": (a.get("types") or {}).get("resourceTypeGeneral"),
        "url": a.get("url"),
    }


def looks_truncated(doi):
    """A DOI cut short by line-wrapping or a copy-paste slip, not an invented one.

    Real suffixes are rarely this short. Reporting these as unregistered would
    accuse a genuine reference, so they get their own status and a prompt to
    check the source document.
    """
    suffix = doi.split("/", 1)[1] if "/" in doi else ""
    return len(suffix) < 5


def from_doi_org(doi):
    """Ask doi.org itself, which knows every registration agency (mEDRA, JaLC, KISTI, CNKI,
    Airiti, ...), not only Crossref and DataCite. Returns (status, meta): meta is None when
    the handle does not exist (404) or doi.org did not answer clearly."""
    if re.search(r"(?:^|/)\.\.?(?:/|$)", doi):
        # "." and ".." segments would move the request to another path on doi.org
        return None, None
    quoted = urllib.parse.quote(doi, safe="/")
    status, body = fetch("https://doi.org/api/handles/" + quoted)
    if status != 200 or not isinstance(body, dict) or body.get("responseCode") != 1:
        return status, None
    url = next((v.get("data", {}).get("value") for v in body.get("values") or []
                if v.get("type") == "URL"), None)
    agency = "doi.org"
    ra_status, ra = fetch("https://doi.org/ra/" + quoted)
    if ra_status == 200 and isinstance(ra, list) and ra and isinstance(ra[0], dict) and ra[0].get("RA"):
        agency = ra[0]["RA"]
    return status, {"registrant": agency, "title": "", "authors": [], "year": None,
                    "container": "", "volume": None, "issue": None, "pages": None,
                    "type": None, "url": url}


def check(doi, email=None):
    status, meta = from_crossref(doi, email)
    if meta:
        return {"doi": doi, "status": "REGISTERED", "http": status, **meta}
    if status == 404:
        ds_status, ds_meta = from_datacite(doi)
        if ds_meta:
            return {"doi": doi, "status": "REGISTERED", "http": ds_status, **ds_meta}
        if ds_status == 404:
            # Crossref and DataCite are two of about ten agencies. Only doi.org can say a
            # DOI does not exist anywhere.
            h_status, h_meta = from_doi_org(doi)
            if h_meta:
                return {"doi": doi, "status": "REGISTERED", "http": h_status, **h_meta}
            if h_status != 404:
                return {"doi": doi, "status": "UNCLEAR", "http": h_status,
                        "note": "Crossref and DataCite do not hold it, and doi.org did not answer"}
            if looks_truncated(doi):
                return {"doi": doi, "status": "TRUNCATED?", "http": 404}
            return {"doi": doi, "status": "NOT REGISTERED", "http": 404}
    if status is None:
        return {"doi": doi, "status": "NETWORK ERROR", "http": None}
    return {"doi": doi, "status": "UNCLEAR", "http": status}


def check_item(item, email=None):
    """check() for one extracted DOI, allowing for a line break in the source.

    A DOI that was rejoined across a line break, or cut at one, and that no registry holds
    is far more likely a copy slip than an invention, so it is reported TRUNCATED? with a
    note, never NOT REGISTERED. When the break followed a hyphen, the DOI is also tried
    without it, since PDF hyphenation adds hyphens that are not part of the DOI."""
    doi = item["doi"]
    res = check(doi, email)
    if res["status"] != "NOT REGISTERED" or not item.get("wrapped"):
        return res
    head = item.get("head") or ""
    if item["wrapped"] == "joined" and head.endswith("-"):
        alt = head[:-1] + doi[len(head):]
        alt_res = check(alt, email)
        if alt_res["status"] == "REGISTERED":
            alt_res["note"] = "the source splits this DOI over a line break after a hyphen; " \
                              "found without the hyphen"
            return alt_res
    note = ("rejoined across a line break in the source, but no registry holds it; check the "
            "DOI in the source document" if item["wrapped"] == "joined" else
            "the source breaks the line inside this DOI, so it is probably cut short; check the "
            "source document")
    return {**res, "status": "TRUNCATED?", "note": note}


def coverage_block(results):
    """The shared coverage block. A DOI is decided when a registry answered clearly:
    REGISTERED, NOT REGISTERED, or TRUNCATED? (the suffix is too short to be real).
    UNCLEAR and NETWORK ERROR mean 'not checked' and are undecided."""
    reasons = {}
    for r in results:
        key = {"UNCLEAR": "lookup_unclear", "NETWORK ERROR": "network_error"}.get(r["status"])
        if key:
            reasons[key] = reasons.get(key, 0) + 1
    undecided = sum(reasons.values())
    return {"unit": "DOIs", "items": len(results), "decided": len(results) - undecided,
            "undecided": undecided, "reasons": dict(sorted(reasons.items())),
            "suppressed": 0,
            "notes": ["a registered DOI shows the DOI is real, not that the citation matches it"]}


def describe_coverage(block):
    text = "decided %d of %d %s" % (block["decided"], block["items"], block["unit"])
    if block["undecided"]:
        why = ", ".join("%s %d" % (k, v) for k, v in
                        sorted(block["reasons"].items(), key=lambda kv: -kv[1]))
        text += "; %d could not be checked (%s)" % (block["undecided"], why)
    return text


def decided_share(block):
    return round(100.0 * block["decided"] / block["items"], 1) if block["items"] else None


def render(results):
    width = max([len(r["doi"]) for r in results] + [3])
    verdicts = {}
    for r in results:
        verdicts[r["status"]] = verdicts.get(r["status"], 0) + 1
        mark = {
            "REGISTERED": "ok  ",
            "NOT REGISTERED": "GONE",
            "TRUNCATED?": "CUT ",
            "NETWORK ERROR": "err ",
            "UNCLEAR": "?   ",
        }.get(r["status"], "?   ")
        print(f"{mark} {r['doi']:<{width}}  {r['status']}")
        if r.get("note"):
            print(f"     note: {r['note']}")
        if r.get("title"):
            authors = r.get("authors") or []
            shown = authors[0] if authors else "?"
            if len(authors) > 1:
                shown += f" et al. ({len(authors)} authors)"
            bits = [b for b in (r.get("container"), str(r.get("year") or "")) if b]
            print(f"     {r['title']}")
            print(f"     {shown} | {' | '.join(bits)} | {r.get('registrant')}")
        print()
    print("-- " + ", ".join(f"{v} {k.lower()}" for k, v in sorted(verdicts.items())))
    if verdicts.get("NOT REGISTERED"):
        print("\nAn unregistered DOI is strong evidence of invention -- but read the source")
        print("text first. Word autocorrects hyphens inside DOIs into en dashes, and a DOI")
        print("split over a line break loses characters; both look identical to a fake.")
    if verdicts.get("TRUNCATED?"):
        print("\nTRUNCATED? = the suffix is too short to be a real DOI. Nearly always a")
        print("copy-paste or line-wrap slip in the document, NOT a fabricated reference.")
    if verdicts.get("UNCLEAR") or verdicts.get("NETWORK ERROR"):
        print("\nSome lookups did not complete. UNCLEAR and NETWORK ERROR mean 'not checked'")
        print("-- never treat them as evidence that a reference does not exist.")
    print("\nA registered DOI proves the DOI is real, NOT that the citation matches it.")
    print("Compare the metadata above against what each citation claims.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dois", nargs="*", help="DOIs to check")
    ap.add_argument("--file", help="file of DOIs or prose containing them")
    ap.add_argument("--email", help="contact email for Crossref's polite pool")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--with-coverage", action="store_true",
                    help="with --json, print {\"coverage\": ..., \"results\": [...]} instead of "
                         "the bare list")
    ap.add_argument("--min-coverage", type=float, metavar="PCT",
                    help="exit 3 if fewer than PCT percent of the DOIs were decided and none "
                         "was NOT REGISTERED")
    ap.add_argument("--delay", type=float, default=0.2, help="seconds between requests")
    args = ap.parse_args()

    # Windows consoles default to cp1252 and hard-crash on curly quotes and accented
    # author names, which are ordinary in bibliographic metadata.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    text = " ".join(args.dois)
    if args.file:
        with open(args.file, encoding="utf-8", errors="replace") as fh:
            text += "\n" + fh.read()
    if not text.strip() and not sys.stdin.isatty():
        text += "\n" + sys.stdin.read()

    items = extract(text)
    if not items:
        sys.exit("No DOIs found. Pass them as arguments, via --file, or on stdin.")

    results = []
    for i, item in enumerate(items):
        results.append(check_item(item, args.email))
        if i + 1 < len(items):
            time.sleep(args.delay)

    block = coverage_block(results)
    if args.json:
        json.dump({"coverage": block, "results": results} if args.with_coverage else results,
                  sys.stdout, indent=2)
        print()
        print("coverage: " + describe_coverage(block), file=sys.stderr)
    else:
        render(results)
        print("\nCoverage: " + describe_coverage(block))

    if any(r["status"] == "NOT REGISTERED" for r in results):
        sys.exit(1)
    share = decided_share(block)
    if args.min_coverage is not None and (share is None or share < args.min_coverage):
        print("Coverage is below --min-coverage %g." % args.min_coverage, file=sys.stderr)
        sys.exit(3)
    sys.exit(0)


if __name__ == "__main__":
    main()
