# verify-references

A Claude skill that checks whether the citations in a bibliography actually exist — and
flags the ones that were invented, whether by a language model or by a bad night with a
reference manager.

Fabricated citations are the most common serious failure in AI-assisted writing. They are
also the hardest to spot by eye, because a generated reference is *designed* to look
plausible: real authors, a real journal, a well-formed DOI, a title that fits the claim a
little too neatly. The only reliable test is to look every one of them up.

## What it does

For each reference it finds, the skill:

1. resolves the DOI against doi.org, Crossref and DataCite — an unregistered DOI is the
   strongest signal there is;
2. searches Crossref, OpenAlex, Europe PMC and CORE by exact title, distinctive phrase,
   and author + year;
3. compares the record it finds against the citation as written — authors, year, journal,
   volume, pages — because a real DOI bolted onto the wrong title is a classic tell;
4. checks whether the work has been retracted;
5. assigns one of five verdicts and shows the evidence behind it.

| Verdict | Meaning |
|---|---|
| **VERIFIED** | Found; key fields match. |
| **REAL BUT MIS-CITED** | The work exists; the citation gets details wrong. |
| **UNVERIFIABLE** | Not found, but it is a type the open indexes cover poorly. |
| **LIKELY FABRICATED** | Not found, and it is a type that *should* have been found. |
| **CONFIRMED FABRICATED** | Unregistered DOI, no record anywhere, authors have no such work. |

## The two design rules

**It never judges a reference from the model's own memory.** Recognising a title is not
evidence. Model recall is the exact mechanism that fabricates citations in the first
place, so it cannot be the thing that audits them. Every verdict rests on a lookup made
during the run, and names the source that produced it.

**"Not found" is never reported as "fake".** Open indexes miss books, chapters, theses,
government and NGO reports, standards, most pre-1970 work, much non-English work, and
many conference papers. A tool that calls a real citation fabricated does more harm than
one that misses a fake, so absence of evidence gets its own verdict — UNVERIFIABLE — and
the fabrication verdicts require positive evidence, spelled out in the report.

## Install

Clone into your personal skills directory, and it is available in every project:

```bash
git clone https://github.com/seun-john/verify-references ~/.claude/skills/verify-references
```

Or into a single project, to share it with a repo via version control:

```bash
git clone https://github.com/seun-john/verify-references .claude/skills/verify-references
```

Claude Code picks it up on the next session. Nothing else to configure: every data source
is a free, keyless, open API.

## Use

Just ask, in whatever words come naturally:

```
check whether these references are real
are any of these citations made up?
verify the bibliography in thesis-draft.docx
/verify-references
```

Hand it a pasted list, a `.bib` or `.ris` file, or a whole manuscript. Given a manuscript
it also checks whether each source actually supports the sentence citing it — a real
paper cited for something it never said is its own kind of problem.

### The bundled scripts

All three run standalone, without Claude in the loop.

```bash
python scripts/check_dois.py --file bibliography.txt
```

Scrapes DOIs out of prose, so you can pipe a whole reference list at it. Exit code 1 if
any DOI is unregistered, which makes it usable as a pre-submission check in CI.

```bash
python scripts/check_books.py --file bibliography.txt
```

Picks the book-like entries out of a reference list and checks them against Open Library
and Crossref's monograph index. Books are the blind spot in citation checking — Crossref
and PubMed barely carry them, so a journal-only checker reports even Bronfenbrenner's
*The ecology of human development* as missing. Matching requires the author's surname on
the catalogue record, and tolerates the subtitle and edition-year drift that breaks naive
title comparison.

```bash
python scripts/check_titles.py --file bibliography.txt
```

Looks up the entries that have no DOI (articles without one, reports, theses, pre-1970
work), by title, in Crossref and OpenAlex, and compares the best record with the citation:
first author, year, and the journal of an article or the institution of a thesis. It reports
`FOUND` (everything comparable agrees), `FOUND_DIFFERS` (the work exists but the citation
disagrees, and says where), `FOUND_REVIEW` (same title and author, but the year of a book or
chapter differs, which editions and reprints explain as often as an error), `AMBIGUOUS`
(several works share the title and none is by the author cited), `NOT FOUND` and
`NETWORK ERROR`. The last three are undecided: `NOT FOUND` is a prompt to look elsewhere, never
a verdict, because open indexes miss books, theses, reports and much else. A title match is
accepted only when the title is very close, and a citation with only a publisher or institution
is never matched to a journal article or chapter that shares its title. It reads APA
(`Author, A. (2020). Title. Journal, 12(3), 45-67.`), numbered lists and endnotes (`1.`, `[2]`),
Harvard (`Author, A. (2020) 'Title', Journal, 12(3), pp. 45-67.`), Turabian and Chicago notes
(`Given Surname, "Title," Journal 12, no. 3 (2020): 45-67.`), Vancouver
(`Surname AB, Other C. Title. Journal. 2020;12(3):45-67.`) and endnotes with the year after the
journal. A reference wrapped over two lines is joined back together, British and American
spellings of a title count as the same (`utilisation` and `utilization`), and an organisation
author is reported as `not compared` rather than silently skipped. Entries with a DOI are skipped
unless you pass `--all`. It stops if neither index answers a control query, rather than report
false absences.

**Coverage.** All three scripts end by saying how much they could decide, for example `Coverage: decided 41 of 48 DOIs; 7 could not be checked (network_error 7)`. In `--json` mode the line goes to stderr so stdout stays JSON. `check_dois.py --json` still prints a bare list; add `--with-coverage` to get `{"coverage": ..., "results": [...]}` instead. `check_books.py --json` and `check_titles.py --json` have a `coverage` key next to `results`. A DOI is decided when a registry answered clearly (registered, not registered, or truncated); `UNCLEAR` and `NETWORK ERROR` are undecided. A book is decided when a catalogue answered (found, or not in the catalogues, which is a prompt to look, not a verdict); a failed lookup or a title too short to search is undecided. Entries that do not look like books are not checked unless you pass `--all`, and the notes say how many were left out. `--min-coverage PCT` exits 3 when fewer than PCT percent were decided; for DOIs an unregistered DOI (exit 1) still wins.

`check_dois.py` rejoins a DOI broken over a line, reads DOIs that contain `<>[]` (SICI and
Ecological Society DOIs) or `%2F`, and asks doi.org itself (which knows every registration
agency, such as mEDRA and JaLC) before it calls a DOI `NOT REGISTERED`. A DOI that was broken over
a line and is still not found is reported `TRUNCATED?`, never `NOT REGISTERED`. `check_books.py`
reads numbered lists and counts every line it could not read in the coverage notes.

**Network.** The scripts need outbound HTTPS to api.crossref.org, api.datacite.org, doi.org,
api.openalex.org, openlibrary.org and www.googleapis.com. Behind a firewall that blocks them, the
control query fails and the script stops rather than report false absences.

The tests in `tests/` run offline: `python -m pytest tests`.

## Sources

Crossref · OpenAlex · DataCite · Europe PMC (PubMed content) · CORE · Open Library ·
ClinicalTrials.gov · Unpaywall · Google Books

All free and open. No key required for any of them. Google Scholar is deliberately not
used: it has no public API and forbids scraping.

If your environment has literature-search MCP tools connected, the skill will prefer them
for speed, but it never depends on them.

## Limits

Worth being honest about:

- It confirms that a work **exists** and that a citation **describes it correctly**. It
  does not assess whether the work is any good, or whether the field agrees with it.
- Coverage is the coverage of open metadata. Books, chapters, standards, legal and
  regional-language sources land in UNVERIFIABLE more often than they should.
- OpenAlex limits keyless use to a daily budget shared by everyone on the same network
  address. When it is spent (HTTP 429 with a long `Retry-After`), `check_titles.py` stops
  waiting, uses Crossref alone, and says so; matches that need OpenAlex come back
  `NOT FOUND` or `NETWORK ERROR`, not wrong.
- Publishers are not compared, so a book cited under the wrong publisher is not caught.
- Claim-checking against a manuscript needs the full text to be reachable. Behind a
  paywall, it can compare against the abstract only, and will say so.
- It reports evidence, not intent. "Not found in any index searched" is a finding;
  "written by AI" is a conclusion for a human to draw.

## Contributing

Issues and PRs welcome — particularly new sources for badly-covered material (books,
non-English journals, regional indexes) and real-world cases where the rubric got a
verdict wrong. A false accusation against a genuine citation is the highest-priority bug
in this repo.

## Licence

MIT. See [LICENSE](LICENSE).


## Research paper

This tool was evaluated, with and without each tool, in an open preprint: Oluwawalemi, O. J. (2026). Do Verification Tools Improve on an AI Reader? A With-and-Without Evaluation of Fifteen Open-Source Tools for AI-Assisted Research. Zenodo. https://doi.org/10.5281/zenodo.23404947

The test corpora, truth labels, verdicts and scripts are in the same Zenodo record. Independent replication and testing are welcome. Please open an issue to share results.
