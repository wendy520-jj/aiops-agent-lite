"""从随应用发布的小型手册中检索排查方法。"""

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

BOOK = Path(__file__).with_name("runbook.md")


class RunbookQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    q: str | None = Field(default=None, min_length=1, max_length=80)


class Passage(BaseModel):
    source_id: str
    title: str
    text: str


class RunbookUnavailable(Exception):
    """手册或检索引擎不可用，不能把故障当成查无结果。"""


def load_passages(service: str) -> dict[str, Passage]:
    sections = re.split(r"^## ", BOOK.read_text(encoding="utf-8"), flags=re.MULTILINE)
    if len(sections) == 1:
        raise RunbookUnavailable("No sections")

    passages = {}
    for section in sections[1:]:
        heading, _, body = section.partition("\n")
        owner, key, title = heading.split(maxsplit=2)
        if owner != service:
            continue
        source_id = f"{owner}#{key}"
        if source_id in passages or not body.strip():
            raise RunbookUnavailable("Duplicate source or empty section")
        passages[source_id] = Passage(source_id=source_id, title=title, text=body.strip())
    return passages


def tokens(text: str) -> list[str]:
    """错误率 → 错误、误率。英文指标名 error_rate 保持完整。"""
    result = []
    for word in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text.lower()):
        if word.isascii() or len(word) == 1:
            result.append(word)
        else:
            result.extend(word[i:i + 2] for i in range(len(word) - 1))
    return result


def search(service: str, query: str) -> list[Passage]:
    terms = tokens(query)
    if not terms:
        return []
    try:
        passages = load_passages(service)
        if not passages:
            return []
        # 先按服务过滤，再用这个服务的段落计算 BM25 排名。
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("""
                CREATE VIRTUAL TABLE docs USING fts5(
                    source UNINDEXED, words, tokenize = 'unicode61 tokenchars ''_'''
                )
            """)
            for source, passage in passages.items():
                key = source.split("#", 1)[1]
                words = tokens(f"{key} {passage.title} {passage.text}")
                db.execute("INSERT INTO docs VALUES (?, ?)", (source, " ".join(words)))
            match = " OR ".join(f'"{term}"' for term in dict.fromkeys(terms))
            rows = db.execute(
                "SELECT source FROM docs WHERE docs MATCH ? ORDER BY bm25(docs), source LIMIT 3",
                (match,),
            )
            return [passages[row[0]] for row in rows]
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise RunbookUnavailable("Cannot search runbook") from exc


def check_citation(passages: list[Passage], source_id: str, quote: str) -> bool:
    """仅核对本次检索的来源和原文。结论能否由此推出仍需复核。"""
    return bool(quote.strip()) and any(
        p.source_id == source_id and quote in p.text for p in passages
    )
