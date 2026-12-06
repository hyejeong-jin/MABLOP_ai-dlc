"""Property 5: provenance sources are unique and only `fact` segments carry verified source links.

Feature: ai-draft-development-chatbot, Property 5: provenance source는 중복되지 않고 출처 유형을 속이지 않는다
**Validates: Requirements 5.2, 5.5, 6.7, 6.8**

build_provenance is a pure function; no S3, provider or AWS call is made.
"""
from hypothesis import given, settings, strategies as st

import drafting_engine as de

_ids = st.sampled_from(["src_" + c * 32 for c in "abcdef0"])
_labels = st.sampled_from(["fact", "generated", "unverified", "user-input", None])
_text = st.text(alphabet="abc 가나다", min_size=1, max_size=12).filter(str.strip)
_url = st.sampled_from(["https://example.com/a", "http://example.org/b", "javascript:alert(1)", None])

_source = st.fixed_dictionaries({
    "sourceId": _ids, "title": _text, "domain": st.just("example.com"),
    "url": _url, "sourceLabel": _labels, "excerpt": st.just("x"),
})
_fact = st.one_of(_text, st.fixed_dictionaries({"text": _text, "sourceIds": st.lists(_ids, max_size=4)}))
_summary = st.fixed_dictionaries({
    "facts": st.lists(_fact, max_size=5),
    "generatedInterpretation": st.lists(_text, max_size=3),
    "unverified": st.lists(_text, max_size=3),
})
_voc = st.lists(st.fixed_dictionaries({"vocId": st.just("voc_1"), "body": _text}), max_size=3)


@settings(max_examples=100, deadline=None)
@given(sources=st.lists(_source, max_size=8), summary=_summary, voc=_voc, markdown=_text)
def test_provenance_sources_unique_and_non_fact_segments_have_no_links(sources, summary, voc, markdown):
    ctx = {"sources": sources, "summary": summary, "voc": voc, "runId": None, "runStatus": None}

    prov = de.build_provenance("d", markdown, ctx, False)

    listed = [s["sourceId"] for s in prov["sources"]]
    assert len(listed) == len(set(listed))  # unique source IDs
    first = {}
    for s in sources:
        first.setdefault(s["sourceId"], s)
    # only sources whose first occurrence is a fact are listed, with the first occurrence's data
    assert set(listed) == {i for i, s in first.items() if (s.get("sourceLabel") or "fact") == "fact"}
    for seg in prov["segments"]:
        if seg["label"] == "fact":
            assert seg["sourceIds"] and set(seg["sourceIds"]) <= set(listed)
        else:
            assert seg["label"] in ("generated", "unverified", "user-input")
            assert seg["sourceIds"] == []
