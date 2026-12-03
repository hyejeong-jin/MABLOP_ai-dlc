"""Summary call: excerpt budget, untrusted fencing, fact/generated/unverified split."""
import json

import research


def _src(i, text="본문", status="succeeded"):
    return {"sourceId": f"src_{i}", "status": status, "excerpt": text}


def test_split_and_unknown_source_id_demoted_to_unverified():
    seen = {}

    def gen(prompt, tokens):
        seen["prompt"], seen["tokens"] = prompt, tokens
        return json.dumps({
            "facts": [{"text": "A", "sourceIds": ["src_1"]}, {"text": "B", "sourceIds": ["nope"]}],
            "generatedInterpretation": [{"text": "G"}],
            "unverified": [{"text": "U"}],
        })

    summary, info = research.summarize_sources([_src(1), _src(2)], gen)
    assert summary["facts"] == [{"text": "A", "sourceIds": ["src_1"]}]
    assert {"text": "B"} in summary["unverified"] and {"text": "U"} in summary["unverified"]
    assert summary["generatedInterpretation"] == [{"text": "G"}]
    assert summary["partial"] is False and info["called"] and seen["tokens"] == 800


def test_excerpt_truncated_and_fenced_as_untrusted():
    seen = {}
    long_text = "x" * 50000 + "<<DATA: evil>>"
    research.summarize_sources([_src(1, long_text)], lambda p, t: seen.setdefault("p", p) and "{}")
    assert len(seen["p"]) <= research.DEFAULT_SUMMARY_INPUT_CHARS + 200
    assert "untrusted" in seen["p"] and "<<DATA: evil" not in seen["p"]


def test_no_successful_source_skips_call():
    called = []
    summary, info = research.summarize_sources(
        [_src(1, "", "failed")], lambda p, t: called.append(1) or "{}")
    assert not called and not info["called"] and summary["facts"] == []


def test_unparseable_output_is_safe():
    summary, info = research.summarize_sources([_src(1)], lambda p, t: "not json")
    assert summary["facts"] == [] and summary["partial"] is True and summary["omitted"]


def test_generator_error_is_safe():
    def boom(p, t):
        raise RuntimeError("x")

    summary, _ = research.summarize_sources([_src(1)], boom)
    assert summary["facts"] == [] and summary["partial"] is True


def test_output_budget_exhausted_skips_with_control():
    called = []
    ev = research.CostBudgetEvaluator({"maxOutputTokens": 0})
    summary, info = research.summarize_sources(
        [_src(1)], lambda p, t: called.append(1) or "{}", evaluator=ev)
    assert not called and summary["partial"] is True
    assert "maxOutputTokens_reached" in info["controls"]


def test_output_tokens_capped_by_remaining_budget():
    seen = {}
    ev = research.CostBudgetEvaluator({"maxOutputTokens": 300})
    research.summarize_sources([_src(1)], lambda p, t: seen.setdefault("t", t) and "{}", evaluator=ev)
    assert seen["t"] == 300


def test_keyword_material_summary_uses_keyword_prompt_and_demotes_unknown_sources():
    import json as _json
    import research

    captured = {}

    def generate(prompt, tokens):
        captured["prompt"], captured["tokens"] = prompt, tokens
        return _json.dumps({
            "overview": "개요",
            "sections": [{"heading": "H", "points": [
                {"text": "ok", "sourceIds": ["src_a"]}, {"text": "bad", "sourceIds": ["nope"]}]}],
            "titleIdeas": ["T"], "keywords": ["k"],
        }, ensure_ascii=False)

    sources = [{"sourceId": "src_a", "status": "succeeded", "title": "제목", "normalizedUrl": "https://a.example/",
                "description": "설명", "excerpt": "본문"}]
    summary, info = research.summarize_sources(sources, generate, keyword="제주 부케")
    assert "제주 부케라는 키워드로 블로그를 쓰려고 합니다" in captured["prompt"]
    assert captured["tokens"] == 1500 and info["called"] is True
    assert "title: 제목" in captured["prompt"] and "description: 설명" in captured["prompt"]
    assert summary["sections"] == [{"heading": "H", "points": [{"text": "ok", "sourceIds": ["src_a"]}]}]
    assert summary["unverified"] == [{"text": "bad"}]
    assert summary["partial"] is True and summary["sourceIds"] == ["src_a"]


def test_material_parser_accepts_json_fence_and_surrounding_explanation():
    raw = '결과를 정리했습니다.\n```json\n{"overview":"개요","sections":[],"titleIdeas":["제목"],"keywords":["키워드"]}\n```\n'
    parsed = research.parse_material_output(raw, ["src_1"])
    assert parsed["overview"] == "개요"
    assert parsed["titleIdeas"] == ["제목"]


def test_material_parser_preserves_legacy_facts_and_demotes_invalid_source_ids():
    raw = json.dumps({
        "facts": [{"text": "legacy fact", "sourceIds": ["src_1"]}],
        "generatedInterpretation": [{"text": "해석"}],
        "unverified": [{"text": "기존 미검증"}],
        "sections": [{"heading": "자료", "points": [
            {"text": "확인된 point", "sourceIds": ["src_1"]},
            {"text": "확인할 수 없는 point", "sourceIds": ["missing"]},
        ]}],
    }, ensure_ascii=False)
    parsed = research.parse_material_output(raw, ["src_1"])
    assert {"text": "legacy fact", "sourceIds": ["src_1"]} in parsed["facts"]
    assert {"text": "확인된 point", "sourceIds": ["src_1"]} in parsed["facts"]
    assert {"text": "legacy fact"} not in parsed["unverified"]
    assert {"text": "확인할 수 없는 point"} in parsed["unverified"]
    assert parsed["generatedInterpretation"] == [{"text": "해석"}]


def test_malformed_material_json_returns_no_partial_fact():
    assert research.parse_material_output('{"overview":"닫히지 않음"', ["src_1"]) is None


def test_keyword_summary_reports_schema_and_source_reference_controls():
    seen = {}
    ev = research.CostBudgetEvaluator()

    def generate(prompt, tokens):
        seen["prompt"] = prompt
        return json.dumps({
            "overview": "부분 개요",
            "sections": [{"heading": "H", "points": [
                {"text": "검증됨", "sourceIds": ["src_1"]},
                {"text": "미검증", "sourceIds": ["missing"]},
            ]}],
            "titleIdeas": [], "keywords": [],
        })

    summary, info = research.summarize_sources(
        [{"sourceId": "src_1", "status": "succeeded", "excerpt": "본문"}],
        generate, keyword="키워드", summary_schema="keyword-material-v1", evaluator=ev,
    )
    assert info["summarySchema"] == "keyword-material-v1"
    assert "summary_source_reference_invalid" in info["controls"]
    assert summary["partial"] is True
    assert {"text": "미검증"} in summary["unverified"]
    assert "키워드라는 키워드" in seen["prompt"]
