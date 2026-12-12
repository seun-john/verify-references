"""Regression tests for the December 2026 review. Offline: every lookup is replaced."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dois = load("check_dois")
books = load("check_books")
titles = load("check_titles")


# ---------------------------------------------------------------- check_dois: extraction

class TestDoiExtraction:
    def test_a_doi_wrapped_after_a_hyphen_is_rejoined(self):
        assert dois.extract_dois("https://doi.org/10.1186/s12884-\n019-2650-0") == ["10.1186/s12884-019-2650-0"]

    def test_a_doi_wrapped_after_a_dot_is_rejoined(self):
        text = "Social Science & Medicine, 220, 1-9. https://doi.org/10.1016/j.socscimed.\n2018.10.020"
        assert dois.extract_dois(text) == ["10.1016/j.socscimed.2018.10.020"]

    def test_a_doi_wrapped_with_windows_line_ends_and_indent_is_rejoined(self):
        assert dois.extract_dois("doi:10.1186/s12884-\r\n    019-2650-0.") == ["10.1186/s12884-019-2650-0"]

    def test_the_next_numbered_entry_is_not_glued_onto_a_doi(self):
        text = "Ecology, 2, 3. https://doi.org/10.1234/abcdef.\n2. Smith, J. (2010). Next one."
        assert dois.extract_dois(text) == ["10.1234/abcdef"]

    def test_the_next_author_is_not_glued_onto_a_doi(self):
        text = "Ecology, 2, 3. https://doi.org/10.1234/abcdef.\nSmith, J. (2010). Next one."
        assert dois.extract_dois(text) == ["10.1234/abcdef"]

    def test_sici_doi_with_angle_brackets_is_kept_whole(self):
        doi = "10.1002/(SICI)1097-4636(199707)36:1<1::AID-JBM1>3.0.CO;2-T"
        assert dois.extract_dois("J Biomed Mater Res, 36(1). https://doi.org/" + doi) == [doi]

    def test_esa_doi_with_square_brackets_is_kept_whole(self):
        doi = "10.1890/0012-9658(2006)87[1611:ATTHMF]2.0.CO;2"
        assert dois.extract_dois("Ecology 87(7). doi:" + doi + ".") == [doi]

    def test_a_closing_bracket_that_belongs_to_the_prose_is_dropped(self):
        assert dois.extract_dois("(https://doi.org/10.1016/S0140-6736(20)30183-5)") == ["10.1016/S0140-6736(20)30183-5"]
        assert dois.extract_dois("<https://doi.org/10.1234/abcde>") == ["10.1234/abcde"]
        assert dois.extract_dois("[doi:10.1234/abcde]") == ["10.1234/abcde"]

    def test_curly_quotes_and_query_strings_are_not_part_of_the_doi(self):
        assert dois.extract_dois("doi: 10.4314/ahs.v19i1.1”") == ["10.4314/ahs.v19i1.1"]
        assert dois.extract_dois("https://doi.org/10.1234/abcde?via=ihub") == ["10.1234/abcde"]

    def test_a_percent_encoded_doi_is_decoded(self):
        assert dois.extract_dois("https://doi.org/10.1000%2F182") == ["10.1000/182"]
        assert dois.extract_dois("https://doi.org/10.1002/%28SICI%291097") == ["10.1002/(SICI)1097"]


# ---------------------------------------------------------------- check_dois: doi.org

def stub_fetch(answers):
    """answers maps a URL prefix to (status, body); the first matching prefix wins."""
    def fetch(url, accept="application/json", tries=4):
        for prefix, answer in answers.items():
            if url.startswith(prefix):
                return answer
        raise AssertionError("unexpected URL " + url)
    return fetch


NOWHERE = {"https://api.crossref.org/": (404, None), "https://api.datacite.org/": (404, None)}


class TestDoiOrg:
    def test_a_doi_held_by_another_agency_is_registered(self, monkeypatch):
        monkeypatch.setattr(dois, "fetch", stub_fetch({
            **NOWHERE,
            "https://doi.org/api/handles/": (200, {"responseCode": 1, "values": [
                {"type": "URL", "data": {"value": "https://www.francoangeli.it/x"}}]}),
            "https://doi.org/ra/": (200, [{"DOI": "10.3280/SES2013-002004", "RA": "mEDRA"}]),
        }))
        r = dois.check("10.3280/SES2013-002004")
        assert r["status"] == "REGISTERED"
        assert r["registrant"] == "mEDRA" and r["url"] == "https://www.francoangeli.it/x"

    def test_only_a_doi_org_miss_is_not_registered(self, monkeypatch):
        monkeypatch.setattr(dois, "fetch", stub_fetch({**NOWHERE, "https://doi.org/api/handles/": (404, None)}))
        assert dois.check("10.1234/abcdefgh")["status"] == "NOT REGISTERED"

    def test_doi_org_not_answering_is_unclear_not_unregistered(self, monkeypatch):
        monkeypatch.setattr(dois, "fetch", stub_fetch({**NOWHERE, "https://doi.org/api/handles/": (None, {"error": "x"})}))
        assert dois.check("10.1234/abcdefgh")["status"] == "UNCLEAR"

    def test_the_handle_url_keeps_the_slash_and_escapes_the_rest(self, monkeypatch):
        seen = []

        def fetch(url, accept="application/json", tries=4):
            seen.append(url)
            return (404, None)
        monkeypatch.setattr(dois, "fetch", fetch)
        dois.check("10.1002/(SICI)1097-4636(199707)36:1<1::AID-JBM1>3.0.CO;2-T")
        handle = [u for u in seen if "/api/handles/" in u][0]
        assert handle.startswith("https://doi.org/api/handles/10.1002/") and "<" not in handle

    def test_dot_segments_never_reach_doi_org(self, monkeypatch):
        seen = []

        def fetch(url, accept="application/json", tries=4):
            seen.append(url)
            return (404, None)
        monkeypatch.setattr(dois, "fetch", fetch)
        r = dois.check("10.1234/../../api/other")
        assert not any("doi.org/" in u for u in seen)
        assert r["status"] == "UNCLEAR"


class TestWrappedDoiVerdicts:
    def run(self, monkeypatch, capsys, text, verdicts):
        monkeypatch.setattr(dois, "check", lambda doi, email=None: {"doi": doi, "http": 404,
                                                                      "status": verdicts.get(doi, "NOT REGISTERED")})
        monkeypatch.setattr(dois.time, "sleep", lambda _s: None)
        monkeypatch.setattr(sys, "argv", ["check_dois.py", text, "--json"])
        with pytest.raises(SystemExit) as stop:
            dois.main()
        return stop.value.code, json.loads(capsys.readouterr().out)

    def test_a_doi_cut_at_a_line_end_is_truncated_not_unregistered(self, monkeypatch, capsys):
        code, rows = self.run(monkeypatch, capsys, "https://doi.org/10.1016/j.socscimed.\nSmith, J. (2010).", {})
        assert code == 0 and rows[0]["status"] == "TRUNCATED?"

    def test_a_rejoined_doi_that_no_registry_has_is_not_called_unregistered(self, monkeypatch, capsys):
        code, rows = self.run(monkeypatch, capsys, "https://doi.org/10.1186/s12884-\n019-2650-0", {})
        assert code == 0 and rows[0]["status"] == "TRUNCATED?" and "line break" in rows[0]["note"]

    def test_a_hyphen_added_at_the_break_is_tried_without_it(self, monkeypatch, capsys):
        code, rows = self.run(monkeypatch, capsys, "https://doi.org/10.1016/j.soc-\nscimed.2018.10.020",
                              {"10.1016/j.socscimed.2018.10.020": "REGISTERED"})
        assert code == 0 and rows[0]["status"] == "REGISTERED"
        assert rows[0]["doi"] == "10.1016/j.socscimed.2018.10.020"

    def test_an_unbroken_unregistered_doi_still_fails_the_run(self, monkeypatch, capsys):
        code, rows = self.run(monkeypatch, capsys, "https://doi.org/10.1234/abcdefgh", {})
        assert code == 1 and rows[0]["status"] == "NOT REGISTERED"


# ---------------------------------------------------------------- check_books

class TestBooks:
    def run(self, monkeypatch, capsys, tmp_path, text, *argv):
        refs = tmp_path / "refs.txt"
        refs.write_text(text, encoding="utf-8")
        monkeypatch.setattr(books, "self_test", lambda: True)
        monkeypatch.setattr(books, "controls", lambda: {"Open Library": True})
        checked = []

        def check(cited, live):
            checked.append(cited)
            return {"status": "FOUND", "match": None, "searched": ["Open Library"]}
        monkeypatch.setattr(books, "check", check)
        monkeypatch.setattr(sys, "argv", ["check_books.py", "--file", str(refs), "--json", *argv])
        with pytest.raises(SystemExit):
            books.main()
        return checked, json.loads(capsys.readouterr().out)

    def test_numbered_entries_are_checked_not_dropped(self, monkeypatch, capsys, tmp_path):
        text = ("1. Bronfenbrenner, U. (1979). The ecology of human development. Harvard University Press.\n"
                "2) Creswell, J. W. (2014). Research design: Qualitative, quantitative and mixed methods "
                "approaches (4th ed.). Sage.\n"
                "[3] Polit, D. F., & Beck, C. T. (2017). Nursing research: Generating and assessing evidence "
                "for nursing practice (10th ed.). Wolters Kluwer.\n")
        checked, data = self.run(monkeypatch, capsys, tmp_path, text)
        assert [c["surname"] for c in checked] == ["Bronfenbrenner", "Creswell", "Polit"]
        assert data["coverage"]["items"] == 3

    def test_lines_that_could_not_be_read_are_reported(self, monkeypatch, capsys, tmp_path):
        text = ("Bronfenbrenner, U. (1979). The ecology of human development. Harvard University Press.\n"
                "Adewuyi EO, Auta A. Antenatal care in Nigeria: a handbook for nurses. Ibadan University Press; 2019.\n")
        _checked, data = self.run(monkeypatch, capsys, tmp_path, text)
        assert any("1 line was not in a form this script can read" in n for n in data["coverage"]["notes"])

    def test_a_reference_wrapped_over_two_lines_is_one_reference(self, monkeypatch, capsys, tmp_path):
        text = ("Bronfenbrenner, U. (1979). The ecology of human development: experiments by\n"
                "nature and design. Harvard University Press.\n")
        checked, _data = self.run(monkeypatch, capsys, tmp_path, text)
        assert len(checked) == 1 and checked[0]["title"].endswith("nature and design")

    @pytest.mark.parametrize("line", [
        "Okafor, C. (2020). Women and work in Lagos markets. SAGE Open, 10(2), 1-12.",
        "Ade, B. (2001). Inflation and growth in Nigeria since independence. Oxford Economic Papers, 53, 100-120.",
    ])
    def test_journal_articles_from_book_publishers_are_not_books(self, line):
        assert not books.looks_like_book(line)

    @pytest.mark.parametrize("line", [
        "Creswell, J. W. (2014). Research design (4th ed.). Sage.",
        "Ake, C. (1996). Democracy and development in Africa. Oxford University Press.",
    ])
    def test_books_are_still_books(self, line):
        assert books.looks_like_book(line)

    def test_a_short_surname_must_match_a_whole_name(self):
        cited = {"title": "Yoruba proverbs and their meanings", "surname": "Ade", "year": 2001}
        m = books._match(cited, "Yoruba proverbs and their meanings in daily life", ["Adebayo Adeyemi"], 2001)
        assert m is None or not m["author_matched"]
        m = books._match(cited, "Yoruba proverbs and their meanings", ["Tunde Ade"], 2001)
        assert m and m["author_matched"]


# ---------------------------------------------------------------- check_titles: parsing

TITLE = "Determinants of antenatal care utilisation in Nigeria"


class TestTitleStyles:
    @pytest.mark.parametrize(("line", "journal"), [
        ("1. Emmanuel O. Adewuyi and Asa Auta, “Determinants of Antenatal Care Utilisation in Nigeria,” "
         "BMC Pregnancy and Childbirth 19, no. 1 (2019): 1–10.", "BMC Pregnancy and Childbirth"),
        ("1. Adewuyi, E.O. and Auta, A. Determinants of antenatal care utilisation in Nigeria. "
         "BMC Pregnancy and Childbirth, 19(1), 2019, pp. 1-10.", "BMC Pregnancy and Childbirth"),
        ("Adewuyi EO, Auta A, Khanal V. Determinants of antenatal care utilisation in Nigeria. "
         "BMC Pregnancy Childbirth. 2019;19(1):1-10.", "BMC Pregnancy Childbirth"),
        ("Adewuyi, E.O., Auta, A. and Khanal, V. (2019) 'Determinants of antenatal care utilisation in "
         "Nigeria', BMC Pregnancy and Childbirth, 19(1), pp. 1-10.", "BMC Pregnancy and Childbirth"),
        ("12. Adewuyi, E. O., Auta, A., & Khanal, V. (2019). Determinants of antenatal care utilisation in "
         "Nigeria. BMC Pregnancy and Childbirth, 19(1), 1-10.", "BMC Pregnancy and Childbirth"),
    ], ids=["turabian", "lcu-endnote", "vancouver", "harvard", "numbered-apa"])
    def test_each_style_yields_surname_year_title_and_journal(self, line, journal):
        e = titles.parse_entry(line)
        assert e["surname"] == "Adewuyi"
        assert e["year"] == 2019
        assert titles.fold(e["title"]) == titles.fold(TITLE)
        assert titles.journal_of(e["rest"]) == journal

    def test_a_harvard_title_with_an_apostrophe_inside(self):
        e = titles.parse_entry("Okafor, C. (2020) 'Women's work in Lagos markets and family health', "
                               "Journal of Gender Studies, 4(1), pp. 2-9.")
        assert e["title"] == "Women's work in Lagos markets and family health"

    def test_abbreviations_do_not_end_the_title(self):
        e = titles.parse_entry("Okafor, C. (2020). Effects of e.g. diet vs. exercise on blood pressure in Ibadan. "
                               "Nigerian Journal of Medicine, 12(2), 3-9.")
        assert e["title"] == "Effects of e.g. diet vs. exercise on blood pressure in Ibadan"

    def test_an_organisation_is_still_not_a_surname(self):
        e = titles.parse_entry("World Health Organization. (2016). WHO recommendations on antenatal care for a "
                               "positive pregnancy experience. World Health Organization.")
        assert e["surname"] is None and e["year"] == 2016
        assert e["title"].startswith("WHO recommendations on antenatal care")

    def test_a_reference_wrapped_over_two_lines_is_joined(self):
        lines = ["Adewuyi, E. O. (2019). Determinants of antenatal care utilisation in",
                 "Nigeria. BMC Pregnancy and Childbirth, 19(1), 1-10.",
                 "Hardin, G. (1968). The tragedy of the commons. Science, 162, 1243-1248."]
        joined = titles.join_wrapped(lines)
        assert len(joined) == 2 and joined[0].endswith("19(1), 1-10.")


class TestTitleMatching:
    @pytest.mark.parametrize(("british", "american"), [
        (TITLE, "Determinants of antenatal care utilization in Nigeria"),
        ("Health-seeking behaviour of mothers", "Health-seeking behavior of mothers"),
        ("Anaemia and haemoglobin levels in paediatric patients", "Anemia and hemoglobin levels in pediatric patients"),
        ("Evaluation of an immunisation programme in Oyo State", "Evaluation of an immunization program in Oyo State"),
        ("Counselling at a primary health centre in Ibadan", "Counseling at a primary health center in Ibadan"),
    ])
    def test_british_and_american_spellings_match(self, british, american):
        assert titles.title_score(british, american) >= titles.MATCH_THRESHOLD

    @pytest.mark.parametrize(("cited", "record", "same"), [
        ("Lancet", "The Lancet Global Health", False),
        ("Science", "Science Advances", False),
        ("BMC Public Health", "Public Health", False),
        ("Lancet", "The Lancet", True),
        ("Malar J", "Malaria Journal", True),
        ("Proc Natl Acad Sci U S A",
         "Proceedings of the National Academy of Sciences of the United States of America", True),
    ])
    def test_a_different_journal_with_a_shared_word_is_different(self, cited, record, same):
        assert titles.same_journal(cited, record) is same

    def test_a_given_name_first_record_name_still_matches(self):
        cited = titles.parse_entry("Adewuyi, E. O. (2019). " + TITLE + ". BMC Pregnancy and Childbirth, 19(1), 1-10.")
        rec = {"source": "OpenAlex", "title": TITLE, "families": ["Adewuyi Emmanuel"], "years": [2019],
               "container": "BMC Pregnancy and Childbirth", "type": "article", "doi": None}
        assert titles.compare(cited, rec) == ([], [])

    def test_a_corporate_author_says_the_author_was_not_compared(self):
        cited = titles.parse_entry("World Health Organization. (2016). WHO recommendations on antenatal care for a "
                                   "positive pregnancy experience. World Health Organization.")
        rec = {"source": "Crossref", "title": cited["title"], "families": ["Smith"], "years": [2016],
               "container": "", "type": "report", "doi": None}

        def search(title, surname):
            return [rec]
        r = titles.check(cited, [search])
        assert r["status"] == "FOUND" and r["not_compared"] == ["first author"]
