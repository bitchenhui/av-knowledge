import json
import io
from dataclasses import replace
from datetime import date, timedelta
import tempfile
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import deep_read
from deep_read import EvidenceRejected, PaperSource, extract_pages, make_reading, record_rejection, select_due
from llm_review import LLM, OutputBudgetExceeded


def source(exposed=(1, 2, 3, 4)):
    return PaperSource("===== 第 2/4 页 =====\n原文方法", "https://arxiv.org/pdf/1234.0000v1",
                       4, "a" * 64, frozenset(exposed))


def item(version="1234.0000v1"):
    return {
        "id": "paper:arxiv:" + version.split("v")[0],
        "title": "Fixture paper", "source": {"external_id": version},
        "time": {"published": "2026-12-22"}, "entities": [],
        "assessment": {"decision": "deep_read", "relevance": "high"}, "summaries": {},
    }


def reply(card, note="a note [p.2]"):
    return note + "\n\n```paper-evidence\n" + json.dumps(card) + "\n```"


class EvidenceTests(unittest.TestCase):
    def candidate_fixture(self):
        page_text = {
            1: "The retrieval depth is three for each rubric.",
            2: "Here similarity means cosine similarity.",
            3: "Results rose from 61.60% to 64.44% on held-out tasks.",
            4: "Only synthetic tasks were evaluated in this study.",
        }
        reading_source = replace(source(), page_text=page_text)
        catalog_id, candidates = deep_read.candidate_catalog(reading_source)
        method, extra, finding, limit = candidates
        selection = {
            "catalog_id": catalog_id, "method": [method, extra], "findings": [[finding]], "limitation": [limit],
        }
        return reading_source, selection

    def test_candidate_selection_restores_exact_cross_page_anchors(self):
        reading_source, selection = self.candidate_fixture()
        model = Mock()
        model.chat.return_value = json.dumps(selection)
        note, card = deep_read.make_candidate_reading(model, item(), reading_source, compact=True)
        self.assertEqual([a["page"] for a in card["evidence"]["method"]], [1, 2])
        self.assertEqual(card["method"], " … ".join(reading_source.page_text[i] for i in (1, 2)))
        self.assertIn("61.60%", note)
        self.assertIn("#page=4", note)
        self.assertEqual(card["source_sha256"], reading_source.digest)
        self.assertEqual(deep_read.candidate_catalog(reading_source), deep_read.candidate_catalog(reading_source))
        model.chat.assert_called_once()
        self.assertTrue(model.chat.call_args.kwargs["single_attempt"])

    def test_candidate_rejects_stale_source_wrong_page_and_invalid_shapes(self):
        reading_source, selection = self.candidate_fixture()
        for changed in (
            replace(reading_source, digest="b" * 64),
            replace(reading_source, url=reading_source.url.replace("v1", "v2")),
            replace(reading_source, page_text={**reading_source.page_text, 4: "A different evaluation scope."}),
        ):
            with self.assertRaisesRegex(EvidenceRejected, "catalog_id: does not match"):
                deep_read.checked_candidate_selection(selection, changed)
            new_id, _ = deep_read.candidate_catalog(changed)
            with self.assertRaisesRegex(EvidenceRejected, "unknown candidate ID"):
                deep_read.checked_candidate_selection(dict(selection, catalog_id=new_id), changed)
        method, second = selection["method"]
        cases = [
            (dict(selection, method=[second, method]), "physical page and excerpt order"),
            (dict(selection, limitation=[method]), "duplicate candidate ID"),
            (dict(selection, method=[method.replace("p1:", "p99:")]), "unknown candidate ID"),
            (dict(selection, method=[{"page": 1, "quote": "fabricated"}]), "expected a candidate ID string"),
            (dict(selection, findings=[]), "selection.findings: expected"),
            (dict(selection, limitation=[]), "selection.limitation: expected"),
            ({k:v for k,v in selection.items() if k != "method"}, "selection.method: required field"),
        ]
        for payload, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(EvidenceRejected, reason):
                deep_read.checked_candidate_selection(payload, reading_source)

    def test_candidate_boundaries_keep_numeric_token_and_do_not_fabricate_scope(self):
        page = "context " * 29 + "161.60% remained unchanged on the held-out set."
        excerpts = list(deep_read.excerpt_ranges(page))
        self.assertTrue(any("161.60%" in quote for _, quote in excerpts))
        for start, quote in excerpts:
            self.assertEqual(page[start:start+len(quote)], quote)
            self.assertTrue(12 <= len(quote) <= 240)
        with self.assertRaisesRegex(EvidenceRejected, "no eligible"):
            empty = replace(source((1,)), page_text={1: "n/a"})
            deep_read.candidate_catalog(empty)
        reading_source, selection = self.candidate_fixture()
        model = Mock()
        model.chat.return_value = json.dumps(dict(selection, limitation=[]))
        with self.assertRaisesRegex(EvidenceRejected, "selection.limitation: expected"):
            deep_read.make_candidate_reading(model, item(), reading_source)
        model.chat.assert_called_once()

    def test_compact_preference_preserves_every_valid_result_group(self):
        reading_source, selection = self.candidate_fixture()
        reading_source = replace(reading_source, page_count=5, exposed_pages=frozenset(range(1, 6)),
                                 page_text={**reading_source.page_text, 5: "Fallback cost was 23.5 ms per query."})
        selection["catalog_id"], candidates = deep_read.candidate_catalog(reading_source)
        method, extra, result, limit, second = candidates
        selection.update(method=[method, extra], findings=[[result], [second]], limitation=[limit])
        model = Mock()
        model.chat.return_value = json.dumps(selection)
        summary = {}
        note, card = deep_read.make_candidate_reading(model, item(), reading_source, compact=True,
                                                      response_summary=summary)
        self.assertEqual(card["findings"], [candidates[result]["quote"], candidates[second]["quote"]])
        self.assertIn("优先", model.chat.call_args.args[0])
        self.assertIn("23.5 ms", note)
        self.assertEqual(summary["finding_group_count"], 2)
        self.assertNotIn(second, json.dumps(summary))
        self.assertNotIn("failure_path", summary)
        selection["findings"][1] = ["not-a-real-id"]
        model.chat.return_value = json.dumps(selection)
        with self.assertRaisesRegex(EvidenceRejected, r"findings\[1\]\[0\]: unknown"):
            deep_read.make_candidate_reading(model, item(), reading_source, compact=True)

    def test_candidate_group_diagnostics_and_content_free_summary(self):
        reading_source, selection = self.candidate_fixture()
        valid_id = selection["findings"][0][0]
        cases = (
            ({k:v for k,v in selection.items() if k != "findings"}, "selection.findings", "missing_field", None),
            (dict(selection, findings="private diagnostic fixture"), "selection.findings", "wrong_type", None),
            (dict(selection, findings=[]), "selection.findings", "empty_list", 0),
            (dict(selection, findings=[[valid_id]] * 6), "selection.findings", "too_many_items", 6),
            (dict(selection, findings=[valid_id]), "selection.findings[0]", "wrong_type", 1),
            (dict(selection, findings=[[]]), "selection.findings[0]", "empty_list", 1),
            (dict(selection, findings=[[valid_id] * 5]), "selection.findings[0]", "too_many_items", 1),
            (dict(selection, findings=[[42]]), "selection.findings[0][0]", "wrong_type", 1),
        )
        for payload, path, code, count in cases:
            with self.subTest(path=path, code=code):
                model = Mock()
                model.chat.return_value = json.dumps(payload)
                summary = {}
                with self.assertRaises(EvidenceRejected):
                    deep_read.make_candidate_reading(model, item(), reading_source, compact=True,
                                                     response_summary=summary)
                self.assertEqual(summary["failure_path"], path)
                self.assertEqual(summary["failure_code"], code)
                self.assertEqual(summary["response_status"], "completed")
                self.assertEqual(summary.get("finding_group_count"), count)
                self.assertNotIn("private diagnostic fixture", json.dumps(summary))
                self.assertNotIn(valid_id, json.dumps(summary))
        model = Mock()
        model.chat.return_value = 'not JSON: do not retain me'
        summary = {}
        with self.assertRaises(EvidenceRejected):
            deep_read.make_candidate_reading(model, item(), reading_source, response_summary=summary)
        self.assertEqual(summary, {"response_status": "completed", "failure_path": "JSON", "failure_code": "invalid_json"})

    def anchored_fixture(self):
        quotes = {
            5: "The retrieval depth is three for each current rubric assembled from the round’s trajectory diagnoses.",
            6: "Across both benchmarks and all three backbone models",
            9: "raises held-out and overall success to 61.60% and 64.44%",
            30: "where sim denotes cosine similarity. The retrieval depth is three",
        }
        reading_source = PaperSource("pinned fixture", "https://arxiv.org/pdf/2612.33053v1", 50,
                                     "a" * 64, frozenset(quotes), quotes)
        card = {
            "method": " … ".join([quotes[5], quotes[30]]),
            "findings": [quotes[9]], "limitation": quotes[6],
            "evidence": {
                "method": [{"page": 5, "quote": quotes[5]}, {"page": 30, "quote": quotes[30]}],
                "findings": [[{"page": 9, "quote": quotes[9]}]], "limitation": [{"page": 6, "quote": quotes[6]}],
            },
        }
        return reading_source, card

    def test_actual_cosine_wrong_page_and_correct_cross_page(self):
        reading_source, card = self.anchored_fixture()
        checked = deep_read.checked_anchored_card(card, reading_source)
        self.assertTrue(checked["source_locations"][-1].endswith("#page=30"))
        self.assertEqual(checked["source_version"], "2612.33053v1")
        card["evidence"]["method"][1]["page"] = 5
        with self.assertRaisesRegex(EvidenceRejected, r"evidence.method\[1\].quote.*page 5"):
            deep_read.checked_anchored_card(card, reading_source)

    def test_anchored_card_rejects_fabricated_quote_and_detached_numbers(self):
        reading_source, card = self.anchored_fixture()
        card["findings"][0] += " and 99%"
        with self.assertRaisesRegex(EvidenceRejected, r"findings\[0\]: expected exactly"):
            deep_read.checked_anchored_card(card, reading_source)
        card["evidence"]["findings"][0][0]["quote"] = "this invented benchmark won 99 percent"
        with self.assertRaisesRegex(EvidenceRejected, "no verbatim match"):
            deep_read.checked_anchored_card(card, reading_source)
        self.assertFalse(deep_read.has_complete_excerpt("61.60% held-out", "161.60% held-out"))
        self.assertFalse(deep_read.has_complete_excerpt("accuracy reached 61", "accuracy reached 61.60%"))

    def test_anchored_field_errors_and_one_repair(self):
        reading_source, valid = self.anchored_fixture()
        bad = dict(valid, findings="wrong historical shape (fixture)")
        llm = Mock()
        llm.chat.side_effect = [json.dumps(bad), json.dumps(valid)]
        note, card = deep_read.make_anchored_reading(llm, item("2612.33053v1"), reading_source)
        self.assertIn("#page=30", note)
        self.assertEqual(card["review_status"], "model_extracted")
        self.assertEqual(llm.chat.call_count, 2)
        self.assertIn("findings: expected 1–5 strings", llm.chat.call_args.args[0])
        with self.assertRaisesRegex(EvidenceRejected, r"card.limitation: required"):
            deep_read.checked_anchored_card({k:v for k,v in valid.items() if k != "limitation"}, reading_source)
        valid["evidence"]["limitation"][0]["page"] = True
        with self.assertRaisesRegex(EvidenceRejected, "expected physical page"):
            deep_read.checked_anchored_card(valid, reading_source)
        with self.assertRaisesRegex(EvidenceRejected, "duplicate field"):
            deep_read.parse_card('{"method":"one","method":"two"}')

    def test_missing_limitation_uses_one_repair_and_keeps_grounded_entries(self):
        reading_source, valid = self.anchored_fixture()
        missing = {key: value for key, value in valid.items() if key != "limitation"}
        alternate = json.loads(json.dumps(valid))
        extra = alternate["evidence"]["method"][0]
        alternate["method"] = extra["quote"]
        alternate["evidence"]["method"] = [extra]
        alternate["findings"] = [extra["quote"]]
        alternate["evidence"]["findings"] = [[extra]]
        llm = Mock()
        llm.chat.side_effect = [json.dumps(missing), json.dumps(alternate)]
        _, card = deep_read.make_anchored_reading(llm, item("2612.33053v1"), reading_source)
        first, repair = [call.args[0] for call in llm.chat.call_args_list]
        for key in ("card.method", "card.findings", "card.limitation", "card.evidence.limitation"):
            self.assertIn(key, first)
        self.assertIn("card.limitation: required field", repair)
        self.assertIn(valid["evidence"]["method"][1]["quote"], repair)
        self.assertIn("findings 与 evidence.findings 均保持 1 项", repair)
        self.assertEqual(card["method"], valid["method"])
        self.assertEqual(card["evidence"]["method"], valid["evidence"]["method"])
        self.assertEqual(card["findings"], valid["findings"])
        self.assertEqual(card["evidence"]["findings"], valid["evidence"]["findings"])
        self.assertEqual(card["limitation"], valid["limitation"])
        self.assertTrue(all(call.kwargs["single_attempt"] for call in llm.chat.call_args_list))

    def test_repair_cannot_invent_limitation_or_spawn_third_request(self):
        reading_source, valid = self.anchored_fixture()
        missing = {key: value for key, value in valid.items() if key != "limitation"}
        fabricated = json.loads(json.dumps(valid))
        fabricated["limitation"] = "This invented limitation cannot be inferred."
        fabricated["evidence"]["limitation"][0]["quote"] = fabricated["limitation"]
        for reply, diagnosis in (
            (missing, "card.limitation: required field"),
            (fabricated, r"evidence.limitation\[0\].quote: no verbatim match"),
            (dict(valid, limitation=123), "limitation: expected non-empty string"),
        ):
            with self.subTest(diagnosis=diagnosis):
                llm = Mock()
                llm.chat.side_effect = [json.dumps(missing), json.dumps(reply)]
                with self.assertRaisesRegex(EvidenceRejected, diagnosis):
                    deep_read.make_anchored_reading(llm, item("2612.33053v1"), reading_source)
                self.assertEqual(llm.chat.call_count, 2)

    def test_anchored_daily_rejects_atomically_and_does_not_write_version_twice(self):
        reading_source, valid = self.anchored_fixture()
        failed = dict(valid, limitation=[])
        llm = Mock(usage={"in": 1, "out": 1})
        llm.chat.side_effect = [json.dumps(failed), json.dumps(failed), json.dumps(valid)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items, notes = root / "kb/items/papers", root / "docs/auto"
            items.mkdir(parents=True)
            notes.parent.mkdir()
            config = root / "llm.yaml"
            config.write_text("{}")
            for version in ("2612.33053v1", "2612.44444v1"):
                row = item(version)
                row["time"]["published"] = "2026-12-21" if version == "2612.33053v1" else "2026-12-22"
                (items / (version.split("v")[0] + ".yaml")).write_text(yaml.safe_dump(row))
            with (patch.multiple(deep_read, ROOT=root, ITEMS=items, DOCS_AUTO=notes, CONFIG=config),
                  patch.object(deep_read, "LLM", return_value=llm),
                  patch.object(deep_read, "read_source", side_effect=lambda row: replace(
                      reading_source, url="https://arxiv.org/pdf/" + row["source"]["external_id"])),
                  patch.object(deep_read.subprocess, "run", return_value=Mock(returncode=0)),
                  patch.object(sys, "argv", ["deep_read.py", "--limit", "2", "--anchored-evidence"])):
                self.assertEqual(deep_read.main(), 0)
                output = notes / "2612.33053.md"
                self.assertIn("#page=30", output.read_text())
                stamp = output.stat().st_mtime_ns
                self.assertEqual(deep_read.main(), 0)
                self.assertEqual(stamp, output.stat().st_mtime_ns)
            self.assertFalse((notes / "2612.44444.md").exists())
            self.assertEqual(yaml.safe_load((items / "2612.44444.yaml").read_bytes())["summaries"], {})
            self.assertEqual(llm.chat.call_count, 3)

    def test_only_typed_output_exhaustion_recovers_full_read(self):
        compact = reply(dict(method="method [p.2]", findings=["result [p.3]"], limitation="fixture"))
        model = Mock()
        reserve = Mock(return_value=True)
        model.chat.side_effect = [OutputBudgetExceeded("budget"), compact]
        note, card = make_reading(model, item(), source(), [], reserve_compact=reserve)
        self.assertIn("#page=2", note)
        self.assertTrue(card["source_locations"][-1].endswith("#page=3"))
        self.assertTrue(model.chat.call_args.args[0].endswith(source().text))
        self.assertNotIn("max_tokens",model.chat.call_args.kwargs)
        self.assertTrue(model.chat.call_args.kwargs["single_attempt"])
        reserve.assert_called_once_with()
        for failure in (RuntimeError("INCOMPLETE_OUTPUT:max_output_tokens"), TimeoutError("read"), "malformed"):
            with self.subTest(failure=failure):
                model.reset_mock()
                reserve.reset_mock()
                model.chat.side_effect = [failure]
                with self.assertRaises((RuntimeError, TimeoutError, EvidenceRejected)):
                    make_reading(model, item(), source(), [], reserve_compact=reserve)
                reserve.assert_not_called()
                model.chat.assert_called_once()

    def test_compact_keeps_page_gate_and_never_uses_third_call(self):
        model = Mock()
        bad = reply(dict(method="method [p.2]", findings=["result [p.9]"], limitation="fixture"))
        model.chat.side_effect = [OutputBudgetExceeded("budget"), bad]
        with self.assertRaisesRegex(EvidenceRejected, "out of range"):
            make_reading(model, item(), source(), [], reserve_compact=lambda: True)
        self.assertEqual(model.chat.call_count, 2)
        model.reset_mock()
        model.chat.side_effect = OutputBudgetExceeded("budget")
        with self.assertRaises(OutputBudgetExceeded):
            make_reading(model, item(), source(), [], reserve_compact=lambda: False)
        model.chat.assert_called_once()

    def test_deep_omits_the_review_output_budget(self):
        for wire in ("responses","chat"):
            model=LLM(dict(base_url="https://example.invalid",api_key="fixture",
                           models=dict(deep="glm-5.3",review="flash"),wire=wire,
                           request=dict(max_output_tokens=4000)))
            with patch.object(model,"_post_stream",return_value="ok") as post:
                model.chat("paper",tier="deep")
                payload=post.call_args.args[1]
                self.assertFalse({"max_tokens","max_output_tokens","max_completion_tokens"} & payload.keys())
                model.chat("title")
                self.assertEqual(post.call_args.args[1]["max_output_tokens"],4000)

    def test_compact_catalog_omits_cut_off_experiment_conditions(self):
        items={"a":{"quote":"A search over eight GPUs (one per candidate, totaling"},
               "b":{"quote":"Each sample counts one implemented and evaluated candidate."}}
        self.assertEqual(list(deep_read.compact_excerpts(items)),["b"])
        with self.assertRaisesRegex(EvidenceRejected,"no complete sentence"):
            deep_read.compact_excerpts({"a":items["a"]})

    def test_chinese_explanations_stay_with_their_evidence(self):
        src,payload=self.candidate_fixture()
        payload["analysis"]=dict(method="按评分标准检索",findings=["结果达到 64.44%"],limitation="仅评估合成任务")
        model=Mock()
        model.chat.return_value=json.dumps(payload)
        note,card=deep_read.make_candidate_reading(model,item(),src,compact=True,explain=True)
        self.assertIn("结果达到 64.44%",note)
        self.assertNotIn("analysis",card)
        for invalid in (["结果达到 90%"], [], ["结果达标","多余结论"], ["注入 [p.5]"]):
            payload["analysis"]["findings"]=invalid
            model.chat.return_value=json.dumps(payload)
            with self.assertRaises(EvidenceRejected):
                deep_read.make_candidate_reading(model,item(),src,compact=True,explain=True)

    def test_short_ids_resolve_to_exact_pdf_pages(self):
        reading_source, selection=self.candidate_fixture()
        selection.update(method=["E0001"],findings=[["E0003"]],limitation=["E0004"])
        model=Mock()
        model.chat.return_value=json.dumps(selection)
        _,card=deep_read.make_candidate_reading(model,item(),reading_source,compact=True)
        self.assertEqual(card["evidence"]["findings"][0][0]["page"],3)
        self.assertEqual(card["limitation"],reading_source.page_text[4])

    def test_responses_terminal_reason_and_single_attempt(self):
        model = LLM({"base_url": "https://example.invalid", "api_key": "fixture", "models": {"deep": "fixture"}})
        for reason, expected in (("max_output_tokens", OutputBudgetExceeded), ("content_filter", RuntimeError)):
            body = json.dumps({"type":"response.incomplete","response":{"incomplete_details":{"reason":reason}}})
            with patch("llm_review.urllib.request.urlopen", return_value=io.BytesIO(("data: " + body).encode())) as request:
                with self.assertRaises(expected) as caught:
                    model.chat("fixture", tier="deep", max_tokens=30000, single_attempt=True)
                self.assertIs(type(caught.exception), expected)
                request.assert_called_once()
        with patch("llm_review.urllib.request.urlopen", side_effect=TimeoutError("fixture")) as request:
            with self.assertRaises(RuntimeError):
                model.chat("fixture", tier="deep", max_tokens=30000, single_attempt=True)
            request.assert_called_once()

    def test_daily_run_shares_one_compact_slot_across_papers(self):
        model = Mock(usage={"in": 0, "out": 0})
        model.chat.side_effect = OutputBudgetExceeded("budget")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "kb/items/papers"
            items.mkdir(parents=True)
            config = root / "llm.yaml"
            config.write_text("{}")
            for version in ("2612.11111v1", "2612.22222v1"):
                (items / (version + ".yaml")).write_text(yaml.safe_dump(item(version)))
            with (patch.multiple(deep_read, ROOT=root, ITEMS=items, DOCS_AUTO=root / "docs/auto", CONFIG=config),
                  patch.object(deep_read, "LLM", return_value=model),
                  patch.object(deep_read, "read_source", return_value=source()),
                  patch.object(sys, "argv", ["deep_read.py", "--limit", "2", "--compact-recoveries", "1"])):
                self.assertEqual(deep_read.main(), 1)
        self.assertEqual(model.chat.call_count, 3)
        self.assertEqual(sum(c.kwargs.get("single_attempt", False) for c in model.chat.call_args_list), 1)

    def test_finish_note_with_source_pages(self):
        card = dict(method="method [p.2]", findings=["one finding [p.3]"], limitation="three clips")
        model = Mock()
        model.chat.return_value = reply(card)
        note, output = make_reading(model, item(), source(), [])
        self.assertEqual(len(output["source_locations"]), 2)
        self.assertEqual(output["review_status"], "model_extracted")
        self.assertIn("#page=2", note)
        self.assertNotIn("paper-evidence", note)
        model.chat.assert_called_once()

    def test_missing_card_page_retries_only_card_against_same_source(self):
        initial = dict(method="uncited", findings=["finding [p.3]"], limitation="fixture")
        corrected = dict(initial, method="supported method [p.2]")
        model = Mock()
        reading_source = source()
        model.chat.side_effect = [reply(initial), json.dumps(corrected)]
        note, output = make_reading(model, item(), reading_source, [])
        self.assertIn("a note [p.2]", note)
        self.assertEqual(output["source_sha256"], reading_source.digest)
        self.assertEqual(output["source_locations"], [f"{reading_source.url}#page={n}" for n in (2, 3)])
        self.assertEqual(model.chat.call_count, 2)
        for call in model.chat.call_args_list:
            self.assertTrue(call.args[0].endswith(reading_source.text))
        self.assertIn("card method: missing page marker", model.chat.call_args.args[0])

    def test_retry_rejects_missing_out_of_range_and_unexposed_pages(self):
        model = Mock()
        for claim, reason in (("uncited", "missing page marker"), ("claim [p.5]", "out of range"),
                              ("claim [p.3]", "no text in model input")):
            with self.subTest(claim=claim):
                model.chat.reset_mock()
                card = dict(method="method [p.2]", findings=[claim], limitation="fixture")
                model.chat.side_effect = [reply(card), json.dumps(card)]
                with self.assertRaisesRegex(EvidenceRejected, f"card finding 1: .*{reason}"):
                    make_reading(model, item(), source((1, 2)), [])
                self.assertEqual(model.chat.call_count, 2)

    def test_original_note_requires_its_own_page(self):
        model = Mock()
        card = dict(method="method [p.2]", findings=["finding [p.2]"], limitation="fixture")
        model.chat.return_value = reply(card, "note [p.5]")
        with self.assertRaisesRegex(EvidenceRejected, "note: PDF page out of range"):
            make_reading(model, item(), source(), [])
        model.chat.assert_called_once()

    def test_input_budget_carries_only_text_pages(self):
        pages = [Mock(), Mock(), Mock(), Mock()]
        for page, text in zip(pages, ("first", "   ", "third", "fourth")):
            page.get_text.return_value = text
        first = "===== 第 1/4 页 =====\nfirst"
        third = "===== 第 3/4 页 =====\nthird"
        text, exposed = extract_pages(pages, budget=len(first) + len(third) + 1)
        self.assertEqual(text, first + "\n" + third)
        self.assertEqual(exposed, {1, 3})

    def test_existing_note_keeps_prose_and_gains_card(self):
        raw = dict(method="方法 [p.1]", findings=["结果 [p.2]"], limitation="仅限论文实验")
        llm = Mock()
        llm.chat.return_value = "```json\n" + json.dumps(raw) + "\n```"
        note, card = make_reading(llm, {"summaries": {"deep_dive": "docs/curated.md"}}, source(), [])
        self.assertIsNone(note)
        self.assertEqual(card["source_locations"][-1], "https://arxiv.org/pdf/1234.0000v1#page=2")
        llm.chat.assert_called_once()

    def test_source_version_backoff_preserves_capacity_and_old_receipts(self):
        day = date(2026, 1, 1)
        papers = [dict(id=f"paper:arxiv:2601.0000{i}", source={"external_id": f"2601.0000{i}v1"})
                  for i in range(6)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for item in papers[:3]:
                record_rejection(root, item, day, "a"*64, "missing page")
            record_rejection(root, papers[0], day, "a"*64, "not a second day")
            self.assertEqual(len(list(root.glob("*/*.json"))), 3)
            self.assertEqual(select_due(papers, 3, root, day + timedelta(days=1)), papers[3:])
            self.assertEqual(select_due(papers, 3, root, day + timedelta(days=2)), [*papers[3:5], papers[0]])
            self.assertEqual(select_due(papers[:3], 3, root, day + timedelta(days=2)), papers[:3])
            self.assertEqual(select_due(papers, 0, root, day), [])
            record_rejection(root, papers[0], day + timedelta(days=2), "a"*64, "missing page again")
            self.assertEqual(select_due(papers[:1], 1, root, day + timedelta(days=5)), [])
            self.assertEqual(select_due(papers[:1], 1, root, day + timedelta(days=6)), papers[:1])
            papers[0]["source"]["external_id"] = "2601.00000v2"
            self.assertEqual(select_due(papers[:1], 1, root, day), papers[:1])

    def test_model_or_network_errors_are_not_recordable_paper_rejections(self):
        item = {"summaries": {"deep_dive": "docs/old.md"}}
        model = Mock()
        model.chat.side_effect = RuntimeError("service unavailable")
        with self.assertRaises(RuntimeError):
            make_reading(model, item, source(), [])
        model.chat.side_effect = None
        model.chat.return_value = "not JSON"
        with self.assertRaises(EvidenceRejected):
            make_reading(model, item, source(), [])

    def test_daily_batch_saves_success_but_never_rejected_note(self):
        original = item("2612.11111v1")
        rejected = item("2612.22222v1")
        original["time"]["published"] = "2026-12-21"
        accepted_card = dict(method="method [p.2]", findings=["result [p.2]"], limitation="fixture")
        bad = dict(accepted_card, findings=["result [p.8]"])
        model = Mock(usage={"in": 1, "out": 2})
        model.chat.side_effect = [reply(bad), json.dumps(bad), reply(accepted_card)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items, notes = root / "kb/items/papers", root / "docs/auto"
            items.mkdir(parents=True)
            notes.parent.mkdir()
            config = root / "llm.yaml"
            config.write_text("{}")
            for row in (original, rejected):
                (items / (row["id"].split(":")[-1] + ".yaml")).write_text(yaml.safe_dump(row))
            with (patch.multiple(deep_read, ROOT=root, ITEMS=items, DOCS_AUTO=notes, CONFIG=config),
                  patch.object(deep_read, "LLM", return_value=model),
                  patch.object(deep_read, "read_source", side_effect=lambda row: replace(
                      source(), url="https://arxiv.org/pdf/" + row["source"]["external_id"])),
                  patch.object(deep_read.subprocess, "run", return_value=Mock(returncode=0)),
                  patch.object(sys, "argv", ["deep_read.py", "--limit", "2"])):
                self.assertEqual(deep_read.main(), 0)
            self.assertEqual([p.stem for p in notes.glob("*.md")], ["2612.11111"])
            self.assertEqual(yaml.safe_load((items / "2612.22222.yaml").read_bytes())["summaries"], {})
            [receipt] = list(root.glob("queue/deep-read-rejections/*/*.json"))
            failure = json.loads(receipt.read_text())
            self.assertEqual(failure["source_version"], "2612.22222v1")
            self.assertIn("out of range", failure["reason"])
