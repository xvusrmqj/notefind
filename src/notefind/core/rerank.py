"""本地重排：Qwen3-Reranker（Ollama 运行）。

Ollama 没有原生 /api/rerank，按官方推荐用法走判别式 prompt：
让模型对 <Query, Document> 输出 yes/no，取首 token。
贪心解码（temperature=0）下采样 token 的 logprob 即其真实概率：
- 答 "yes"：score = P(yes)
- 答 "no"：score = 1 - P(no)
一次调用得到连续分数，足以排序。

注意：dengcao/Qwen3-Reranker-0.6B 的 Q8_0 量化是坏的（输出退化为 "3"），
用 F16；经 /api/generate raw + 官方 prompt（含空 <think> 前缀）验证可用。
"""

from __future__ import annotations

import math

import httpx

from .retriever import SearchHit

JUDGE_SYSTEM = (
    "Judge whether the Document meets the requirements based on the Query "
    'and the Instruct provided. Note that the answer can only be "yes" or "no".'
)
INSTRUCT = "Given a note search query, retrieve relevant note chunks that answer the query"

# 送入重排的文档截断长度（按字符粗截，控制 CPU 推理耗时）
_MAX_DOC_CHARS = 2000


def _ollama_base(embed_base_url: str) -> str:
    """http://host:11434/v1 -> http://host:11434（Ollama 原生 API 无 /v1）。"""
    u = embed_base_url.rstrip("/")
    return u[: -len("/v1")] if u.endswith("/v1") else u


def _raw_prompt(query: str, doc: str) -> str:
    return (
        "<|im_start|>system\n"
        + JUDGE_SYSTEM
        + "<|im_end|>\n"
        "<|im_start|>user\n"
        f"<Instruct>: {INSTRUCT}\n"
        f"<Query>: {query}\n"
        f"<Document>: {doc[:_MAX_DOC_CHARS]}<|im_end|>\n"
        "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )


def _score_from_response(data: dict) -> float | None:
    """从 /api/generate 响应解析分数；无法判断相关性时返回 None。

    logprobs 形如 [{"token": "yes", "logprob": -0.169, ...}]（可能缺失，
    此时退化为按 response 文本的 0/1 二值分）。
    """
    token = ""
    logprob: float | None = None
    lp = data.get("logprobs")
    if lp:
        first = lp[0]
        token = str(first.get("token", ""))
        try:
            logprob = float(first.get("logprob"))
        except (TypeError, ValueError):
            logprob = None
    if not token:
        token = str(data.get("response", ""))
    tok = token.strip().lower()
    if not tok:
        return None
    if tok.startswith("yes"):
        # P(yes)；无 logprob 时按贪心 argmax 给满分
        return math.exp(logprob) if logprob is not None else 1.0
    if tok.startswith("no"):
        return 1.0 - math.exp(logprob) if logprob is not None else 0.0
    return None


def _score_one(
    client: httpx.Client, base: str, model: str, query: str, doc: str
) -> float | None:
    r = client.post(
        f"{base}/api/generate",
        json={
            "model": model,
            "prompt": _raw_prompt(query, doc),
            "raw": True,
            "stream": False,
            "options": {"num_predict": 1, "temperature": 0.0},
            "logprobs": True,
        },
        timeout=120,
    )
    r.raise_for_status()
    return _score_from_response(r.json())


def rerank(
    embed_base_url: str,
    model: str,
    query: str,
    hits: list[SearchHit],
    top_n: int,
) -> list[SearchHit]:
    """对 hits 逐条打分，按分数降序取 top_n。

    打分失败（模型异常/输出无法解析）的条目排在已打分条目之后，
    保持原顺序；全部失败时等价于只截断 top_n。
    """
    if not hits:
        return hits
    base = _ollama_base(embed_base_url)
    scored: list[tuple[float, SearchHit]] = []
    unscored: list[SearchHit] = []
    with httpx.Client() as client:
        for h in hits:
            try:
                s = _score_one(client, base, model, query, h.content)
            except Exception:  # noqa: BLE001 — 单条失败不影响整体
                s = None
            if s is None:
                unscored.append(h)
            else:
                scored.append((s, h))
    scored.sort(key=lambda t: t[0], reverse=True)
    ranked = [h for _, h in scored] + unscored
    return ranked[:top_n]
