"""基础表结构：documents / chunks + HNSW 索引（来自 docs/1-basic.md，幂等）。

后续迁移（migrate_001/002/003）在此基础上补列/索引。
"""
import os

import psycopg
from dotenv import load_dotenv

load_dotenv()

DSN = os.environ.get(
    "DATABASE_URL", "postgresql://notefind:123456@localhost:5432/notefind"
)

DDL = [
    """
    CREATE TABLE IF NOT EXISTS documents (
        id BIGSERIAL PRIMARY KEY,
        file_path TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        source_type TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        mtime TIMESTAMPTZ NOT NULL DEFAULT now(),
        kind TEXT NOT NULL DEFAULT 'note',
        mime_type TEXT,
        referenced_by BIGINT[]
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chunks (
        id BIGSERIAL PRIMARY KEY,
        document_id BIGINT NOT NULL
            REFERENCES documents(id)
            ON DELETE CASCADE,
        chunk_index INTEGER NOT NULL,
        heading TEXT,
        content TEXT NOT NULL,
        embedding VECTOR(1024) NOT NULL,
        UNIQUE (document_id, chunk_index)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_chunks_embedding_hnsw
    ON chunks USING hnsw (embedding vector_cosine_ops)
    """,
]


def main() -> None:
    conn = psycopg.connect(DSN)
    try:
        cur = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        if cur.fetchone() is None:
            raise SystemExit("错误: pgvector 扩展未启用（CREATE EXTENSION vector）")
        for stmt in DDL:
            conn.execute(stmt)
            print("OK:", " ".join(stmt.split())[:70])
        conn.commit()
        print("\n基础表就绪（幂等，可重复执行）")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
