"""语义向量 (Phase 7, pgvector-ready): 确定性哈希词袋嵌入 + 余弦相似度。

- 本实现零外部依赖（hashing trick），离线可测；接口与 pgvector 对齐：
  将来切换 `CREATE EXTENSION vector` 后，只需把 embedding 列换成
  Vector(EMBEDDING_DIM) 并把 Python 余弦排序换成 `<=>` 索引排序，
  search_memories 的调用方无需改动。
- 行没有 embedding（历史数据）时相似度记 0，仅按 importance 排序（优雅降级）。
"""
from __future__ import annotations

import hashlib
import math
import re

from runtime import config

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+")


def _tokens(text: str) -> list[str]:
    """中文按二元组（CJK 无空格分词），西文按词。"""
    out: list[str] = []
    for run in _TOKEN_RE.findall(text.lower()):
        if re.match(r"[\u4e00-\u9fff]", run):
            out.append(run)
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
        else:
            out.append(run)
    return out


def embed(text: str) -> list[float]:
    """确定性嵌入：token -> hash -> 桶，L2 归一化。"""
    dim = config.EMBEDDING_DIM
    vec = [0.0] * dim
    tokens = _tokens(text or "")
    if not tokens:
        return vec
    for token in tokens:
        digest = hashlib.md5(token.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
