"""纯函数单元测试（不依赖数据库/外部服务）。"""

from notefind.core.chunker import split_markdown
from notefind.core.config import NoteDir
from notefind.core.rerank import _ollama_base, _score_from_response
from notefind.webapi.app import _escape_like


# ── config.NoteDir.parse ────────────────────────────────────


def test_note_dir_parse():
    nd = NoteDir.parse("zim:/home/u/Notes")
    assert nd.source_type == "zim"
    assert str(nd.path) == "/home/u/Notes"


def test_note_dir_parse_uppercase_and_spaces():
    nd = NoteDir.parse(" Obsidian :/home/u/vault ")
    assert nd.source_type == "obsidian"


def test_note_dir_parse_invalid():
    for raw in ("", "nopath", ":/abs", "zim:"):
        try:
            NoteDir.parse(raw)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝非法条目: {raw!r}")


# ── rerank 辅助函数 ─────────────────────────────────────────


def test_ollama_base_strips_v1():
    assert _ollama_base("http://localhost:11434/v1") == "http://localhost:11434"
    assert _ollama_base("http://localhost:11434/v1/") == "http://localhost:11434"
    assert _ollama_base("http://h:9000") == "http://h:9000"


def test_score_yes_with_logprob():
    import math
    data = {"response": "yes", "logprobs": [{"token": "yes", "logprob": -0.169}]}
    assert abs(_score_from_response(data) - math.exp(-0.169)) < 1e-9


def test_score_no_with_logprob():
    import math
    data = {"response": "No", "logprobs": [{"token": "No", "logprob": -0.1}]}
    assert abs(_score_from_response(data) - (1 - math.exp(-0.1))) < 1e-9


def test_score_binary_fallback_without_logprobs():
    assert _score_from_response({"response": "yes"}) == 1.0
    assert _score_from_response({"response": "no"}) == 0.0


def test_score_unparseable():
    assert _score_from_response({"response": "", "logprobs": []}) is None
    assert _score_from_response({"response": "3"}) is None
    assert _score_from_response({}) is None


# ── ILIKE 转义 ──────────────────────────────────────────────


def test_escape_like():
    assert _escape_like("100%") == r"100\%"
    assert _escape_like("a_b") == r"a\_b"
    assert _escape_like(r"back\slash") == r"back\\slash"
    assert _escape_like("普通") == "普通"


# ── chunker 基本行为 ────────────────────────────────────────


def test_split_markdown_headings_and_code():
    md = """# 项目 A

简介。

## 设计

```python
def foo():
    return 1
```

### 备注

- 点一
- 点二
"""
    chunks = split_markdown(md)
    assert chunks, "应产出至少一个 chunk"
    assert chunks[0].chunk_index == 0
    headings = {c.heading for c in chunks if c.heading}
    assert any("设计" in h for h in headings)
    # 代码块不应被切断
    code_chunks = [c for c in chunks if "def foo()" in c.content]
    assert code_chunks and "return 1" in code_chunks[0].content
