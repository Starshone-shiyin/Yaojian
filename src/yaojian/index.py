"""Index articles into Qdrant + doctor anti-regression check.

Collection layout: named dense vector "dense" (cosine) + sparse vector
"lexical" (IDF modifier). ONE point per article.
"""

from __future__ import annotations

import hashlib
import json
import random
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from .config import Settings, get_settings
from .corpus.parser import Article, parse_corpus
from .embeddings.base import EmbeddingProvider
from .embeddings.factory import get_embedding_provider
from .sparse import lexical_sparse_vector

MANIFEST_PATH = Path("data/index_manifest.json")

DENSE_NAME = "dense"
SPARSE_NAME = "lexical"


def article_point_id(law_name: str, article_label: str) -> str:
    """Shared deterministic point id for a statute article."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{law_name}|{article_label}"))


def point_id(article: Article) -> str:
    # article_label (第N条 / 第N条之一) is 1:1 with article_no for normal
    # articles and additionally disambiguates 之N sub-articles (e.g. 刑法
    # 第一百三十四条之一), which would otherwise collide on article_no.
    return article_point_id(article.law_name, article.article_label)


def norm_point_id(law_name: str, article_no: int) -> str:
    """Point id for a plain 第N条 article (no 之X sub-articles)."""
    from .corpus.parser import int_to_chinese_numeral
    return article_point_id(law_name, f"第{int_to_chinese_numeral(article_no)}条")


def embed_text(article: Article) -> str:
    header = f"《{article.law_name}》{article.chapter_path} {article.article_label}".strip()
    return f"{header}\n{article.text}"


def create_collection(client: QdrantClient, name: str, dim: int, recreate: bool = False) -> None:
    if client.collection_exists(name):
        if not recreate:
            return
        if not name.startswith("yaojian_"):
            raise ValueError(
                f"refusing to recreate collection {name!r}: only names starting "
                "with 'yaojian_' may be recreated"
            )
        client.delete_collection(name)
    client.create_collection(
        collection_name=name,
        vectors_config={
            DENSE_NAME: qm.VectorParams(size=dim, distance=qm.Distance.COSINE),
        },
        sparse_vectors_config={
            SPARSE_NAME: qm.SparseVectorParams(modifier=qm.Modifier.IDF),
        },
    )


def build_index(
    settings: Settings | None = None,
    provider: EmbeddingProvider | None = None,
    client: QdrantClient | None = None,
    corpus_dir: Path = Path("data/corpus"),
    recreate: bool = False,
) -> int:
    settings = settings or get_settings()
    provider = provider or get_embedding_provider(settings)
    client = client or QdrantClient(url=settings.qdrant_url)

    articles = parse_corpus(corpus_dir)
    if not articles:
        raise RuntimeError(f"no articles parsed from {corpus_dir}")

    create_collection(client, settings.collection, provider.dim, recreate=recreate)

    texts = [embed_text(a) for a in articles]
    dense = provider.embed_documents(texts)

    points = [
        qm.PointStruct(
            id=point_id(a),
            vector={
                DENSE_NAME: dense[i],
                SPARSE_NAME: lexical_sparse_vector(texts[i]),
            },
            payload={
                "law_name": a.law_name,
                "category": a.category,
                "article_no": a.article_no,
                "article_label": a.article_label,
                "chapter_path": a.chapter_path,
                "text": a.text,
                "paragraphs": a.paragraphs,
                "embed_model": provider.model_id,
                "embed_text": texts[i],
            },
        )
        for i, a in enumerate(articles)
    ]
    for i in range(0, len(points), 256):
        client.upsert(collection_name=settings.collection, points=points[i : i + 256])

    corpus_files = [
        {"path": str(p.relative_to(corpus_dir.parent)), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(corpus_dir.rglob("*.txt"))
    ]
    manifest = {
        "collection": settings.collection,
        "embed_provider": settings.embedding_provider,
        "embed_model": provider.model_id,
        "embed_dim": provider.dim,
        "point_count": len(points),
        "corpus_files": corpus_files,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(points)


def _spec_basis_refs(spec) -> list:
    """Every BasisRef a claim spec can reach (claim, elements, quantum,
    defenses + sub-items, non-defenses)."""
    refs = list(spec.basis)
    refs += [b for e in spec.elements + spec.quantum_constraints for b in e.basis]
    for d in spec.defenses:
        refs += d.basis
        refs += [b for e in d.elements + d.obligations for b in e.basis]
        if d.blocking_rule:
            refs.append(d.blocking_rule.basis)
    refs += [nd.basis for nd in spec.non_defenses]
    return refs


def check_spec_norms(client: QdrantClient, collection: str, specs: dict) -> None:
    """Every BasisRef reachable from the given specs must exist in the
    collection (paragraph within range when given)."""
    from .graph.pipeline import _fetch_norm
    seen: set[tuple] = set()
    payload_cache: dict[str, dict] = {}
    for spec in specs.values():
        for ref in _spec_basis_refs(spec):
            key = (ref.law_name, ref.article_no, ref.paragraph)
            if key in seen:
                continue
            seen.add(key)
            try:
                _fetch_norm(client, collection, ref, payload_cache)
            except RuntimeError as e:
                raise RuntimeError(f"doctor FAILED: {e}") from e


def doctor(
    settings: Settings | None = None,
    provider: EmbeddingProvider | None = None,
    client: QdrantClient | None = None,
    sample_size: int = 5,
    seed: int = 20260809,
    threshold: float = 0.99,
    specs: dict | None = None,
) -> None:
    """Anti-regression check. Raises RuntimeError on any failure.

    Guards against the historical bug where token IDs (not text) were sent
    to the embedding API, yielding meaningless vectors: re-embeds a sample
    of stored embedded texts and compares cosine similarity with the stored
    dense vectors.
    """
    settings = settings or get_settings()
    provider = provider or get_embedding_provider(settings)
    client = client or QdrantClient(url=settings.qdrant_url)

    if not MANIFEST_PATH.exists():
        raise RuntimeError(f"index manifest missing: {MANIFEST_PATH} — run `index` first")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    if manifest["collection"] != settings.collection:
        raise RuntimeError(
            f"manifest collection {manifest['collection']} != configured {settings.collection}"
        )
    if manifest["embed_model"] != provider.model_id:
        raise RuntimeError(
            f"manifest embed_model {manifest['embed_model']} != current {provider.model_id} "
            "— re-index with --recreate"
        )
    if manifest["embed_dim"] != provider.dim:
        raise RuntimeError(
            f"manifest embed_dim {manifest['embed_dim']} != current {provider.dim}"
        )

    info = client.get_collection(settings.collection)
    if info.points_count != manifest["point_count"]:
        raise RuntimeError(
            f"collection has {info.points_count} points, manifest expects {manifest['point_count']}"
        )

    # Collect ids only (no vectors/payload), paginated, then fetch the sampled
    # points' dense vectors via retrieve.
    ids: list = []
    offset = None
    while True:
        recs, offset = client.scroll(
            collection_name=settings.collection,
            limit=512,
            offset=offset,
            with_vectors=False,
            with_payload=False,
        )
        ids.extend(r.id for r in recs)
        if offset is None:
            break
    if len(ids) != manifest["point_count"]:
        raise RuntimeError(
            f"scrolled {len(ids)} ids, manifest expects {manifest['point_count']}"
        )
    ids.sort(key=str)

    rng = random.Random(seed)
    sampled_ids = [ids[i] for i in sorted(rng.sample(range(len(ids)), min(sample_size, len(ids))))]
    sampled = client.retrieve(
        collection_name=settings.collection,
        ids=sampled_ids,
        with_vectors=[DENSE_NAME],
        with_payload=True,
    )
    sampled = sorted(sampled, key=lambda r: sampled_ids.index(r.id))

    stored = []
    fresh_texts = []
    for r in sampled:
        vec = r.vector[DENSE_NAME] if isinstance(r.vector, dict) else r.vector
        stored.append(np.asarray(vec, dtype=np.float64))
        fresh_texts.append(r.payload["embed_text"])
    fresh = np.asarray(provider.embed_documents(fresh_texts), dtype=np.float64)
    for i, r in enumerate(sampled):
        a, b = stored[i], fresh[i]
        cos = float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
        if cos < threshold:
            raise RuntimeError(
                f"doctor FAILED: point {r.id} ({r.payload.get('law_name')} "
                f"{r.payload.get('article_label')}) re-embedding cosine {cos:.4f} "
                f"< {threshold}. Stored vectors do not match what the current "
                "provider returns for the stored text — the index was likely "
                "built with corrupted inputs (e.g. token IDs instead of text). "
                "Re-index with --recreate."
            )

    # Claim spec bases must all resolve against the live collection. Pass an
    # explicit specs dict (possibly {}) to control/skip this check.
    if specs is None:
        from .graph.specs import enabled_from_settings, load_claim_specs
        specs = load_claim_specs(enabled=enabled_from_settings(settings))
    check_spec_norms(client, settings.collection, specs)
