"""Content-addressed embedding cache: unchanged texts are never re-embedded."""
import numpy as np

from backend.ai.embeddings import CodeEmbedder


class _FakeModel:
    def __init__(self):
        self.encoded = 0

    def encode(self, texts, batch_size=64, show_progress_bar=False):
        self.encoded += len(texts)
        return np.array([[float(len(t)), 1.0] for t in texts], dtype="float32")


def _embedder(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_EMBED_CACHE_DIR", str(tmp_path))
    e = CodeEmbedder.__new__(CodeEmbedder)  # skip loading a real model
    e.model, e._model_name, e._cache = _FakeModel(), "fake-model", None
    return e


def test_only_changed_texts_are_embedded(tmp_path, monkeypatch):
    e = _embedder(tmp_path, monkeypatch)
    first = e.embed_texts(["a", "bb", "ccc"])
    assert e.model.encoded == 3
    again = e.embed_texts(["a", "bb", "cccc"])          # one text changed
    assert e.model.encoded == 4 and e.last_cache_stats == {"total": 3, "embedded": 1, "cached": 2}
    assert again[:2] == first[:2]


def test_cache_persists_across_instances(tmp_path, monkeypatch):
    e1 = _embedder(tmp_path, monkeypatch)
    e1.embed_texts(["x", "y"])
    e2 = _embedder(tmp_path, monkeypatch)
    e2.embed_texts(["x", "y"])
    assert e2.model.encoded == 0
