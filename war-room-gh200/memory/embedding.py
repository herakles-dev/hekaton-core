"""Embedding pipeline for Hekaton 6-tier memory.

Uses all-MiniLM-L6-v2 (384-dim) via ONNX Runtime.
Runs on Grace CPU — never touches GPU.

Model source: sentence-transformers/all-MiniLM-L6-v2 (HuggingFace)
ONNX variant: optimum-exported model stored in ~/.cache/hekaton/models/all-MiniLM-L6-v2/
"""

from __future__ import annotations

import logging
import math
import os
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

logger = logging.getLogger(__name__)

# Default cache location — sits in Grace CPU memory space, never on GPU.
_DEFAULT_MODEL_DIR = Path.home() / ".cache" / "hekaton" / "models" / "all-MiniLM-L6-v2"

# HuggingFace repository that ships a pre-exported ONNX file.  Using the
# optimum-exported variant avoids a heavyweight torch dependency at runtime.
_HF_REPO = "sentence-transformers/all-MiniLM-L6-v2"

# Maximum sequence length.  Mission summaries and SITREP excerpts are well
# within 256 tokens; capping here keeps batched inference predictable.
_MAX_TOKENS = 256

# Expected embedding dimensionality — used for sanity checks throughout.
EMBEDDING_DIM = 384


class EmbeddingEngine:
    """ONNX Runtime inference wrapper for all-MiniLM-L6-v2.

    All inference runs on CPUExecutionProvider.  The Grace CPU on the GH200
    has 72 ARM64 cores; we deliberately cap intra-op threads at 4 so the
    remaining cores stay available for LLM token-sampling orchestration.

    Typical usage::

        engine = EmbeddingEngine()                    # auto-downloads on first run
        vec = engine.embed_text("mission summary")    # list[float], len 384
        vecs = engine.embed_batch(["a", "b", "c"])   # list[list[float]]
        score = engine.similarity(vec, other_vec)     # float in [-1, 1]
    """

    def __init__(self, model_dir: str | None = None) -> None:
        """Load the ONNX model and tokenizer.

        Args:
            model_dir: Path to directory containing ``model.onnx`` and
                ``tokenizer.json``.  Defaults to
                ``~/.cache/hekaton/models/all-MiniLM-L6-v2/``.
                If the directory does not exist or is missing required files,
                ``download_model()`` is called automatically.
        """
        self._model_dir = Path(model_dir) if model_dir else _DEFAULT_MODEL_DIR
        self._session = None  # lazy: initialised in _ensure_loaded()
        self._tokenizer = None
        self._ensure_loaded()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def embed_text(self, text: str) -> list[float]:
        """Embed a single text string.

        Args:
            text: Input string (any length; truncated to _MAX_TOKENS).

        Returns:
            384-dimensional normalised embedding as a Python list of floats.
        """
        return self.embed_batch([text], batch_size=1)[0]

    def embed_batch(
        self, texts: list[str], batch_size: int = 32
    ) -> list[list[float]]:
        """Embed a list of strings in mini-batches.

        Args:
            texts:      List of input strings.
            batch_size: Number of texts per ONNX inference call.  Larger
                        batches amortise tokenisation overhead; keep at 32
                        for typical mission-summary workloads.

        Returns:
            List of 384-dimensional float lists, one per input string.
        """
        if not texts:
            return []

        results: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            chunk = texts[start : start + batch_size]
            embeddings = self._run_batch(chunk)
            results.extend(embeddings)
        return results

    def similarity(self, vec_a: list[float], vec_b: list[float]) -> float:
        """Cosine similarity between two embedding vectors.

        Both vectors are assumed to be unit-normalised (as produced by
        ``embed_text``/``embed_batch``).  If either is the zero vector the
        function returns 0.0 rather than raising.

        Args:
            vec_a: First embedding (len 384).
            vec_b: Second embedding (len 384).

        Returns:
            Cosine similarity in [-1.0, 1.0].
        """
        a = np.asarray(vec_a, dtype=np.float32)
        b = np.asarray(vec_b, dtype=np.float32)
        norm_a = float(np.linalg.norm(a))
        norm_b = float(np.linalg.norm(b))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return float(np.dot(a, b) / (norm_a * norm_b))

    # ------------------------------------------------------------------
    # Model management
    # ------------------------------------------------------------------

    @classmethod
    def download_model(cls, model_dir: str | None = None) -> Path:
        """Download all-MiniLM-L6-v2 and export to ONNX.

        Strategy (in order of preference):
        1. Pull pre-exported ``model.onnx`` from HuggingFace using
           ``huggingface_hub`` (fastest; no torch required at download time).
        2. If ``optimum`` is available, use ``ORTModelForFeatureExtraction``
           to export + save automatically.
        3. Fallback: export via ``transformers`` + ``torch.onnx.export``.

        The tokenizer JSON is fetched via ``huggingface_hub`` in all paths.

        Args:
            model_dir: Destination directory.  Defaults to
                ``~/.cache/hekaton/models/all-MiniLM-L6-v2/``.

        Returns:
            Path to the directory containing ``model.onnx`` and
            ``tokenizer.json``.
        """
        dest = Path(model_dir) if model_dir else _DEFAULT_MODEL_DIR
        dest.mkdir(parents=True, exist_ok=True)

        onnx_path = dest / "model.onnx"
        tokenizer_path = dest / "tokenizer.json"

        logger.info("Downloading all-MiniLM-L6-v2 to %s", dest)

        # --- Step 1: tokenizer (always fetched from HF hub) ---------------
        if not tokenizer_path.exists():
            cls._fetch_tokenizer(dest)

        # --- Step 2: ONNX model -------------------------------------------
        if not onnx_path.exists():
            cls._fetch_onnx_model(dest)

        logger.info("Model ready at %s", dest)
        return dest

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        """Load tokenizer and ONNX session; download model if missing."""
        onnx_path = self._model_dir / "model.onnx"
        tokenizer_path = self._model_dir / "tokenizer.json"

        if not onnx_path.exists() or not tokenizer_path.exists():
            logger.info(
                "Model not found at %s — running download_model()", self._model_dir
            )
            self.__class__.download_model(str(self._model_dir))

        self._tokenizer = self._load_tokenizer(tokenizer_path)
        self._session = self._create_session(onnx_path)

    def _run_batch(self, texts: list[str]) -> list[list[float]]:
        """Tokenise texts, run ONNX inference, return normalised embeddings."""
        # Tokenise --------------------------------------------------------
        encoding = self._tokenizer.encode_batch(texts)

        max_len = max(len(e.ids) for e in encoding)
        max_len = min(max_len, _MAX_TOKENS)

        input_ids = np.zeros((len(texts), max_len), dtype=np.int64)
        attention_mask = np.zeros((len(texts), max_len), dtype=np.int64)
        token_type_ids = np.zeros((len(texts), max_len), dtype=np.int64)

        for i, enc in enumerate(encoding):
            ids = enc.ids[:max_len]
            mask = enc.attention_mask[:max_len]
            length = len(ids)
            input_ids[i, :length] = ids
            attention_mask[i, :length] = mask
            # token_type_ids stays zero (single-segment inputs)

        # Determine which inputs the session actually expects ---------------
        session_input_names = {inp.name for inp in self._session.get_inputs()}

        feed: dict[str, np.ndarray] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in session_input_names:
            feed["token_type_ids"] = token_type_ids

        # Inference -------------------------------------------------------
        outputs = self._session.run(None, feed)

        # outputs[0] shape: (batch, seq_len, hidden) — mean-pool over tokens
        # Some exports place the pooled output at outputs[1]; detect both.
        if outputs[0].ndim == 3:
            token_embeddings = outputs[0]  # (B, T, H)
            pooled = self._mean_pool(token_embeddings, attention_mask)
        else:
            # Pooled output already provided by the model (outputs[0] is (B, H))
            pooled = outputs[0]

        # L2-normalise each vector ----------------------------------------
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        normed = pooled / norms

        return [row.tolist() for row in normed]

    @staticmethod
    def _mean_pool(
        token_embeddings: np.ndarray, attention_mask: np.ndarray
    ) -> np.ndarray:
        """Mean-pool token embeddings, ignoring padding positions.

        Args:
            token_embeddings: shape (batch, seq_len, hidden)
            attention_mask:   shape (batch, seq_len), values 0 or 1

        Returns:
            shape (batch, hidden)
        """
        mask = attention_mask[:, :, np.newaxis].astype(np.float32)  # (B, T, 1)
        summed = (token_embeddings * mask).sum(axis=1)               # (B, H)
        counts = mask.sum(axis=1)                                     # (B, 1)
        counts = np.where(counts == 0, 1.0, counts)
        return summed / counts

    @staticmethod
    def _load_tokenizer(tokenizer_path: Path):
        """Load a HuggingFace fast tokenizer from tokenizer.json.

        Uses the ``tokenizers`` library (Rust-based, ARM64 compatible) rather
        than the heavier ``transformers.AutoTokenizer`` to avoid pulling torch
        as a dependency on the memory-tier host.
        """
        try:
            from tokenizers import Tokenizer

            tok = Tokenizer.from_file(str(tokenizer_path))
            # Enable padding and truncation so encode_batch pads consistently.
            tok.enable_padding(pad_id=0, pad_token="[PAD]")
            tok.enable_truncation(max_length=_MAX_TOKENS)
            return tok
        except ImportError as exc:
            raise ImportError(
                "The 'tokenizers' package is required for EmbeddingEngine. "
                "Install with: pip install 'tokenizers>=0.15.0'"
            ) from exc

    @staticmethod
    def _create_session(onnx_path: Path):
        """Create an ONNX Runtime InferenceSession bound to CPU only."""
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise ImportError(
                "The 'onnxruntime' package is required for EmbeddingEngine. "
                "Install with: pip install 'onnxruntime>=1.17.0'"
            ) from exc

        opts = ort.SessionOptions()
        # Cap threads — don't starve the LLM inference orchestration workers.
        opts.intra_op_num_threads = 4
        opts.inter_op_num_threads = 1
        # Silence verbose runtime logs unless DEBUG is set.
        if os.getenv("HEKATON_DEBUG") != "1":
            opts.log_severity_level = 3  # ERROR only

        session = ort.InferenceSession(
            str(onnx_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )

        # Verify no GPU provider crept in.
        active = session.get_providers()
        if any("CUDA" in p or "TensorRT" in p for p in active):
            raise RuntimeError(
                f"GPU execution provider active — this violates the CPU-only "
                f"constraint for the embedding pipeline. Providers: {active}"
            )

        logger.debug("ONNX session loaded from %s; providers: %s", onnx_path, active)
        return session

    @classmethod
    def _fetch_tokenizer(cls, dest: Path) -> None:
        """Download tokenizer.json from HuggingFace hub."""
        try:
            from huggingface_hub import hf_hub_download

            hf_hub_download(
                repo_id=_HF_REPO,
                filename="tokenizer.json",
                local_dir=str(dest),
            )
            logger.info("tokenizer.json fetched from %s", _HF_REPO)
        except Exception as exc:
            raise RuntimeError(
                f"Failed to download tokenizer from {_HF_REPO}: {exc}"
            ) from exc

    @classmethod
    def _fetch_onnx_model(cls, dest: Path) -> None:
        """Download or export the ONNX model.

        Preference order:
        1. Pre-built ONNX from sentence-transformers repo (``1_Pooling/config.json``
           absent; look under ``onnx/model.onnx`` in the repo).
        2. optimum export if available.
        3. torch.onnx.export fallback.
        """
        # Path 1: pre-exported ONNX shipped inside the HF repo ---------------
        if cls._try_hf_onnx_download(dest):
            return

        # Path 2: optimum auto-export -----------------------------------------
        if cls._try_optimum_export(dest):
            return

        # Path 3: torch.onnx.export fallback ---------------------------------
        cls._torch_onnx_export(dest)

    @classmethod
    def _try_hf_onnx_download(cls, dest: Path) -> bool:
        """Attempt to pull a pre-built model.onnx from the HF repo."""
        try:
            from huggingface_hub import hf_hub_download

            # The sentence-transformers repo ships onnx/model.onnx in some
            # revisions.  Try both paths.
            for candidate in ("onnx/model.onnx", "model.onnx"):
                try:
                    local = hf_hub_download(
                        repo_id=_HF_REPO,
                        filename=candidate,
                        local_dir=str(dest),
                    )
                    # Normalise to dest/model.onnx
                    target = dest / "model.onnx"
                    if Path(local) != target:
                        import shutil
                        shutil.copy(local, target)
                    logger.info("Pre-built ONNX downloaded from %s/%s", _HF_REPO, candidate)
                    return True
                except Exception:
                    logger.debug("HF ONNX download failed for candidate '%s', trying next", candidate, exc_info=True)
                    continue
        except ImportError:
            pass
        return False

    @classmethod
    def _try_optimum_export(cls, dest: Path) -> bool:
        """Export to ONNX via HuggingFace optimum if available."""
        try:
            from optimum.onnxruntime import ORTModelForFeatureExtraction
            from transformers import AutoTokenizer

            logger.info("Exporting model via optimum to %s", dest)
            model = ORTModelForFeatureExtraction.from_pretrained(
                _HF_REPO, export=True
            )
            model.save_pretrained(str(dest))
            # Ensure tokenizer.json is present (may already exist)
            if not (dest / "tokenizer.json").exists():
                tok = AutoTokenizer.from_pretrained(_HF_REPO)
                tok.save_pretrained(str(dest))
            return True
        except Exception as exc:
            logger.debug("optimum export failed (%s) — trying torch fallback", exc)
            return False

    @classmethod
    def _torch_onnx_export(cls, dest: Path) -> None:
        """Export to ONNX via torch.onnx.export (last resort)."""
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer

            logger.info("Exporting model via torch.onnx to %s", dest)
            tokenizer = AutoTokenizer.from_pretrained(_HF_REPO)
            model = AutoModel.from_pretrained(_HF_REPO)
            model.eval()

            dummy_input = tokenizer(
                "hello world",
                return_tensors="pt",
                max_length=_MAX_TOKENS,
                padding="max_length",
                truncation=True,
            )

            with torch.no_grad():
                torch.onnx.export(
                    model,
                    (
                        dummy_input["input_ids"],
                        dummy_input["attention_mask"],
                        dummy_input.get("token_type_ids"),
                    ),
                    str(dest / "model.onnx"),
                    input_names=["input_ids", "attention_mask", "token_type_ids"],
                    output_names=["last_hidden_state", "pooler_output"],
                    dynamic_axes={
                        "input_ids": {0: "batch", 1: "seq"},
                        "attention_mask": {0: "batch", 1: "seq"},
                        "token_type_ids": {0: "batch", 1: "seq"},
                        "last_hidden_state": {0: "batch", 1: "seq"},
                        "pooler_output": {0: "batch"},
                    },
                    opset_version=14,
                )

            if not (dest / "tokenizer.json").exists():
                tokenizer.save_pretrained(str(dest))

            logger.info("torch.onnx export complete")
        except Exception as exc:
            raise RuntimeError(
                f"All ONNX export strategies failed. "
                f"Last error: {exc}. "
                f"Install 'optimum' or 'torch' and retry, or manually place "
                f"model.onnx in {dest}."
            ) from exc
