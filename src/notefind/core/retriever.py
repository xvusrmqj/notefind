"""混合检索：向量 + 全文（RRF 融合），可单路退化（docs/2-hybrid-search.md）。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import LiteralString

from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from .db import get_pool


class RetrievalMode(str, Enum):
    hybrid = "hybrid"
    vector = "vector"
    fts = "fts"


# FTS 查询构造：用 jieba 分词（复用库侧 jiebacfg）取词元，OR 匹配。
# 相比 plainto_tsquery 的整句 AND，问句虚词（"是怎么做的"）不再让全文路空手而归；
# 单字词多为虚词（的/了/吗/里…），过滤掉以减少噪声命中。
# 注意：须放在 CTE 里引用——括号包裹的表达式不能直接作 FROM 项。
_FTS_QUERY_CTE: LiteralString = """q AS (
    SELECT to_tsquery(
        %(cfg)s::regconfig,
        COALESCE((
            SELECT string_agg(DISTINCT quote_literal(t.lexeme), ' | ')
            FROM unnest(to_tsvector(%(cfg)s::regconfig, %(q)s)) AS t(lexeme)
            WHERE length(t.lexeme) > 1
        ), '')
    ) AS query
)"""

# RRF 融合（常数 60），双路各取 top-k；similarity 供阈值过滤（fts 单路为 NULL）
HYBRID_SQL: LiteralString = f"""
WITH {_FTS_QUERY_CTE},
vec AS (
    SELECT id, ROW_NUMBER() OVER (
        ORDER BY embedding <=> %(query_vec)s::vector
    ) AS rank
    FROM chunks
    ORDER BY embedding <=> %(query_vec)s::vector
    LIMIT %(k)s
),
fts AS (
    SELECT id, ROW_NUMBER() OVER (
        ORDER BY ts_rank(content_tsv, q.query) DESC
    ) AS rank
    FROM chunks, q
    WHERE content_tsv @@ q.query
    ORDER BY ts_rank(content_tsv, q.query) DESC
    LIMIT %(k)s
)
SELECT c.id AS chunk_id, c.content, c.heading, d.file_path,
       d.kind, d.mime_type, d.referenced_by,
       COALESCE(1.0 / (60 + v.rank), 0) + COALESCE(1.0 / (60 + f.rank), 0) AS score,
       1 - (c.embedding <=> %(query_vec)s::vector) AS similarity
FROM vec v
FULL JOIN fts f USING (id)
JOIN chunks c ON c.id = COALESCE(v.id, f.id)
JOIN documents d ON d.id = c.document_id
ORDER BY score DESC
LIMIT %(k)s
"""

VECTOR_SQL: LiteralString = """
SELECT c.id AS chunk_id, c.content, c.heading, d.file_path,
       d.kind, d.mime_type, d.referenced_by,
       1 - (c.embedding <=> %(query_vec)s::vector) AS score,
       1 - (c.embedding <=> %(query_vec)s::vector) AS similarity
FROM chunks c
JOIN documents d ON d.id = c.document_id
ORDER BY c.embedding <=> %(query_vec)s::vector
LIMIT %(k)s
"""

FTS_SQL: LiteralString = f"""
WITH {_FTS_QUERY_CTE}
SELECT c.id AS chunk_id, c.content, c.heading, d.file_path,
       d.kind, d.mime_type, d.referenced_by,
       ts_rank(c.content_tsv, q.query) AS score,
       NULL::real AS similarity
FROM chunks c
JOIN documents d ON d.id = c.document_id, q
WHERE c.content_tsv @@ q.query
ORDER BY score DESC
LIMIT %(k)s
"""


@dataclass
class SearchHit:
    chunk_id: int
    content: str
    heading: str | None
    file_path: str
    score: float
    kind: str = "note"  # 'note' | 'attachment'
    mime_type: str | None = None
    referenced_by: list[int] | None = None  # 引用该附件的笔记 document_id
    similarity: float | None = None  # 1-cosine（fts 单路无此值）


def hybrid_search(
    query_vec: list[float],
    query_text: str,
    k: int = 10,
    tsv_config: str = "jiebacfg",
    mode: RetrievalMode = RetrievalMode.hybrid,
) -> list[SearchHit]:
    """混合检索：RRF 融合向量与全文两路；mode 可切换单路。"""
    params: dict = {"k": k, "cfg": tsv_config, "q": query_text}
    if mode is not RetrievalMode.fts:
        params["query_vec"] = query_vec
    if mode is RetrievalMode.hybrid:
        query = HYBRID_SQL
    elif mode is RetrievalMode.vector:
        query = VECTOR_SQL
    else:
        query = FTS_SQL

    with get_pool().connection() as conn:
        register_vector(conn)
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, params)
            return [
                SearchHit(
                    chunk_id=r["chunk_id"],
                    content=r["content"],
                    heading=r["heading"],
                    file_path=r["file_path"],
                    score=float(r["score"]),
                    kind=r.get("kind") or "note",
                    mime_type=r.get("mime_type"),
                    referenced_by=list(r["referenced_by"]) if r.get("referenced_by") else None,
                    similarity=r.get("similarity"),
                )
                for r in cur.fetchall()
            ]
