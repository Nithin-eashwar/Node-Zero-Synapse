from sentence_transformers import SentenceTransformer
from typing import List, Dict
import os


# Model comparison:
#   all-MiniLM-L6-v2:   384-dim, 22M params, fast but lower accuracy
#   all-mpnet-base-v2:  768-dim, 109M params, ~10% better retrieval accuracy
#   all-MiniLM-L12-v2:  384-dim, 33M params, balanced speed/quality
EMBEDDING_MODEL_DEFAULT = "all-mpnet-base-v2"


def _pick_device() -> str:
    """EMBEDDING_DEVICE=cpu|cuda|auto (default auto: GPU when available)."""
    wanted = os.getenv("EMBEDDING_DEVICE", "auto").lower()
    if wanted != "auto":
        return wanted
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


class CodeEmbedder:
    def __init__(self, model_name=None):
        model_name = model_name or os.getenv("EMBEDDING_MODEL", EMBEDDING_MODEL_DEFAULT)
        device = _pick_device()
        print(f"Loading embedding model: {model_name} on {device}...")
        self.model = SentenceTransformer(model_name, device=device)
        self.device = device
        self._model_name = model_name
        self._dim = self.model.get_sentence_embedding_dimension()
        print(f"Embedding model loaded. (dim={self._dim})")

    @property
    def embedding_dim(self) -> int:
        """Return the dimension of the embedding vectors."""
        return self._dim

    def embed_text(self, text):
        return self.model.encode(text).tolist()

    def embed_nodes(self, nodes: List[Dict]):
        """
        Embeds a list of nodes (functions/classes) for search.
        
        Constructs a rich text representation for each node that
        captures its full semantic meaning:
        - Identity (type, name, signature)
        - Purpose (docstring)
        - Structure (parameters, return type, parent class)
        - Relationships (calls, inheritance)
        - Complexity (metrics)
        """
        texts = [self._build_rich_representation(node) for node in nodes]
        if not texts:
            return []
        return self.embed_texts(texts)

    # --- content-addressed cache: unchanged entities are never re-embedded --------------
    def _cache_path(self):
        root = os.getenv("SYNAPSE_EMBED_CACHE_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "synapse", "embeddings")
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in self._model_name)
        return os.path.join(root, f"{safe}.pkl")

    def _load_cache(self):
        if getattr(self, "_cache", None) is None:
            self._cache = {}
            if os.getenv("SYNAPSE_EMBED_CACHE", "1").lower() in ("0", "false", "no"):
                return self._cache
            try:
                import pickle
                with open(self._cache_path(), "rb") as fh:
                    self._cache = pickle.load(fh)
            except (OSError, EOFError, Exception):
                self._cache = {}
        return self._cache

    def _save_cache(self):
        if os.getenv("SYNAPSE_EMBED_CACHE", "1").lower() in ("0", "false", "no"):
            return
        import pickle
        path = self._cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            pickle.dump(self._cache, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)

    def embed_texts(self, texts: List[str]):
        """Batched embedding with a cache keyed by sha1(text): re-indexing after a small change
        only embeds the entities whose text changed (see docs/eval/performance.md)."""
        import hashlib
        cache = self._load_cache()
        keys = [hashlib.sha1(t.encode("utf-8", "replace")).hexdigest() for t in texts]
        missing = sorted({k: t for k, t in zip(keys, texts) if k not in cache}.items())
        self.last_cache_stats = {"total": len(texts), "embedded": len(missing), "cached": len(texts) - len(missing)}
        if missing:
            batch_size = int(os.getenv("EMBEDDING_BATCH_SIZE", "64"))
            vecs = self.model.encode([t for _k, t in missing], batch_size=batch_size, show_progress_bar=False)
            for (k, _t), v in zip(missing, vecs):
                cache[k] = v.astype("float32")
            self._save_cache()
        return [cache[k].tolist() for k in keys]

    def _build_rich_representation(self, node: Dict) -> str:
        """
        Build a semantically rich text representation of a code entity.
        
        This is the text that gets embedded into the vector space.
        Better representations = better search results.
        """
        node_type = node.get("type", "unknown")
        name = node.get("name", "unknown")
        
        text = self._build_class_text(node) if node_type == "class" else self._build_function_text(node)
        from backend.ai.code_text import code_enabled, code_snippet
        if code_enabled():
            code = code_snippet(node)
            if code:
                text = f"{text}\nCode:\n{code}"
        return text

    def _build_function_text(self, node: Dict) -> str:
        """Build rich text for a function/method node."""
        parts = []
        
        # Type and identity
        if node.get("is_method"):
            parent = node.get("parent_class", "")
            parts.append(f"Method {parent}.{node['name']}")
        else:
            parts.append(f"Function {node['name']}")
        
        # Full signature (most important for matching)
        if node.get("signature"):
            parts.append(f"Signature: {node['signature']}")
        
        # File location
        parts.append(f"File: {node.get('file', 'unknown')}")
        
        # Purpose/description
        if node.get("docstring"):
            parts.append(f"Purpose: {node['docstring']}")
        
        # Parameters (helps match queries about inputs)
        params = node.get("parameters", [])
        if params:
            param_strs = []
            for p in params:
                p_str = p.get("name", "?")
                if p.get("type_hint"):
                    p_str += f": {p['type_hint']}"
                if p.get("default_value"):
                    p_str += f" = {p['default_value']}"
                param_strs.append(p_str)
            parts.append(f"Parameters: {', '.join(param_strs)}")
        
        # Return type
        if node.get("return_type"):
            parts.append(f"Returns: {node['return_type']}")
        
        # Parent class context
        if node.get("parent_class"):
            parts.append(f"Class: {node['parent_class']}")
        
        # What it calls (dependencies)
        calls = node.get("calls", [])
        if calls:
            # Filter noise (builtins, self.attribute access)
            meaningful = [c for c in calls 
                         if c not in ("print", "len", "str", "range", "int", "float", "list", "dict", "set", "tuple")
                         and not c.endswith(".append")
                         and not c.endswith(".get")]
            if meaningful:
                parts.append(f"Calls: {', '.join(meaningful[:10])}")
        
        # Complexity (helps match "complex", "risky" queries)
        complexity = node.get("complexity", {})
        if complexity:
            cyc = complexity.get("cyclomatic", 0)
            cog = complexity.get("cognitive", 0)
            loc = complexity.get("lines_of_code", 0)
            if cyc > 5:
                parts.append(f"Complexity: cyclomatic={cyc} cognitive={cog} (high)")
            elif cyc > 1:
                parts.append(f"Complexity: cyclomatic={cyc} cognitive={cog}")
        
        # Special flags
        flags = []
        if node.get("is_async"):
            flags.append("async")
        if node.get("is_generator"):
            flags.append("generator")
        if node.get("is_static"):
            flags.append("static")
        if node.get("is_property"):
            flags.append("property")
        if flags:
            parts.append(f"Flags: {', '.join(flags)}")
        
        return "\n".join(parts)

    def _build_class_text(self, node: Dict) -> str:
        """Build rich text for a class node."""
        parts = []
        
        # Identity
        parts.append(f"Class {node['name']}")
        
        # File
        parts.append(f"File: {node.get('file', 'unknown')}")
        
        # Docstring
        if node.get("docstring"):
            parts.append(f"Purpose: {node['docstring']}")
        
        # Inheritance
        bases = node.get("bases", [])
        if bases:
            parts.append(f"Inherits from: {', '.join(bases)}")
        
        # Methods (critical for matching)
        methods = node.get("methods", [])
        if methods:
            parts.append(f"Methods: {', '.join(methods)}")
        
        # Variables
        class_vars = node.get("class_variables", [])
        if class_vars:
            parts.append(f"Fields: {', '.join(class_vars)}")
        
        inst_vars = node.get("instance_variables", [])
        if inst_vars:
            parts.append(f"Instance variables: {', '.join(inst_vars)}")
        
        # Type flags
        flags = []
        if node.get("is_dataclass"):
            flags.append("dataclass")
        if node.get("is_abstract"):
            flags.append("abstract")
        if node.get("is_protocol"):
            flags.append("protocol")
        if node.get("decorators"):
            flags.extend(node["decorators"])
        if flags:
            parts.append(f"Type: {', '.join(flags)}")
        
        return "\n".join(parts)
