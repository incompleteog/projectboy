import json
import os
import unittest
import xml.etree.ElementTree as ET

from radar import radar

HERE = os.path.dirname(os.path.abspath(__file__))
TOPICS = json.load(open(os.path.join(HERE, "..", "radar", "topics.json")))["topics"]

ARXIV_XML = b"""<?xml version='1.0' encoding='UTF-8'?>
<rss version="2.0"><channel>
<item><title>MemBench: evaluating long-term agent memory</title>
<link>https://arxiv.org/abs/2612.00001</link>
<description>arXiv:2612.00001v1 Announce Type: new
Abstract: We introduce a benchmark for long-term memory in LLM agents and evaluate retrieval augmented memory modules.</description>
<category>cs.AI</category><pubDate>Mon, 15 Dec 2026 00:00:00 -0500</pubDate></item>
<item><title>A Study of Protein Folding</title>
<link>https://arxiv.org/abs/2612.00002</link>
<description>arXiv:2612.00002v1 Announce Type: replace
Abstract: Structural biology only.</description>
<category>cs.AI</category><pubDate>Mon, 15 Dec 2026 00:00:00 -0500</pubDate></item>
</channel></rss>"""

RELEASES_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>v0.9.1</title><link href="https://github.com/ollama/ollama/releases/tag/v0.9.1"/>
<updated>2026-12-15T10:00:00Z</updated></entry>
</feed>"""


class RadarTest(unittest.TestCase):
    def test_parse_arxiv_rss_keeps_paper_and_drops_non_matching_shape(self):
        items = radar.parse_arxiv_rss(ARXIV_XML)
        self.assertEqual([i["id"] for i in items], ["arxiv:2612.00001", "arxiv:2612.00002"])
        self.assertEqual(items[0]["meta"]["announce"], "new")
        self.assertIn("long-term memory", items[0]["abstract"])
        self.assertEqual(items[1]["meta"]["announce"], "replace")

    def test_classify_matches_on_title_keyword_and_requires_two_abstract_hits(self):
        item = {"title": "Agent memory for coding agents", "abstract": "", "source": "arxiv"}
        matched = {m["topic"] for m in radar.classify(item, TOPICS)}
        self.assertIn("agent-memory", matched)
        self.assertIn("coding-agents", matched)
        weak = {"title": "A paper", "abstract": "we mention context once", "source": "arxiv"}
        self.assertEqual(radar.classify(weak, TOPICS), [])

    def test_score_prefers_high_weight_new_title_hits_and_is_zero_when_unmatched(self):
        now = radar.parse_ts("2026-12-16T00:00:00Z")
        base = {"source": "arxiv", "published": "2026-12-15T00:00:00Z", "meta": {"announce": "new"}}
        strong = dict(base, title="LLM agent memory", abstract="")
        m = radar.classify(strong, TOPICS)
        self.assertGreater(radar.score_item(strong, m, now, 48), 2.0)
        self.assertEqual(radar.score_item(strong, [], now, 48), 0.0)

    def test_parse_hn_hits_and_window_filter(self):
        payload = {"hits": [{"objectID": "1", "title": "LLM agent tool calling", "url": "",
                            "created_at": "2026-12-15T12:00:00Z", "points": 80, "num_comments": 20}]}
        items = radar.parse_hn_hits(payload, "agent-architecture", 1.0)
        self.assertEqual(items[0]["id"], "hn:1")
        self.assertIn("news.ycombinator.com/item?id=1", items[0]["url"])

    def test_parse_releases_atom_and_prematch(self):
        items = radar.parse_releases_atom(RELEASES_XML, "ollama/ollama", "local-inference", 0.9)
        self.assertEqual(items[0]["id"], "gh:ollama/ollama@v0.9.1")
        self.assertEqual(items[0]["_pre_matched"], ["local-inference"])

    def test_build_digest_dedupes_marks_new_and_updates_state(self):
        now = radar.parse_ts("2026-12-16T06:00:00Z")
        raw = [
            {"id": "arxiv:2612.00001", "source": "arxiv", "title": "LLM agent memory benchmark",
             "url": "https://arxiv.org/abs/2612.00001", "abstract": "", "published": "2026-12-15T00:00:00Z",
             "meta": {"categories": ["cs.AI"], "announce": "new"}},
            {"id": "arxiv:2612.00001", "source": "arxiv", "title": "LLM agent memory benchmark",
             "url": "https://arxiv.org/abs/2612.00001", "abstract": "", "published": "2026-12-15T00:00:00Z",
             "meta": {"categories": ["cs.MA"], "announce": "new"}},
        ]
        digest, state = radar.build_digest(raw, TOPICS, {}, now, 48, {"run_id": "1"},
                                           [{"name": "arxiv:cs.AI", "ok": True, "items": 1}])
        self.assertEqual(digest["counts"]["unique"], 1)
        self.assertEqual(digest["counts"]["new"], 1)
        self.assertIn("cs.MA", digest["items"][0]["meta"]["categories"])
        self.assertEqual(digest["errors"], [])
        self.assertIn("arxiv:2612.00001", state["seen"])
        digest2, state2 = radar.build_digest(raw, TOPICS, state, now, 48, {"run_id": "2"}, [])
        self.assertEqual(digest2["counts"]["new"], 0)
        self.assertEqual(digest2["items"][0]["new"], False)
        self.assertEqual(len(state2["history"]), 2)

    def test_render_markdown_lists_topics_and_source_errors(self):
        digest = {"generated_at": "2026-12-16T06:00:00Z",
                  "counts": {"fetched": 2, "matched": 1, "new": 1, "kept": 1},
                  "topics": [{"id": "agent-memory", "label": "Agent Memory & Context"}],
                  "items": [{"id": "arxiv:1", "title": "LLM agent memory", "url": "https://arxiv.org/abs/1",
                             "score": 3.4, "source": "arxiv", "primary_topic": "agent-memory", "new": True}],
                  "errors": [{"name": "hn:x", "error": "timeout"}]}
        md = radar.render_markdown(digest)
        self.assertIn("## Agent Memory & Context", md)
        self.assertIn("[NEW] **LLM agent memory**", md)
        self.assertIn("hn:x: timeout", md)


if __name__ == "__main__":
    unittest.main()
