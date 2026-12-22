"""Appearance embeddings for object crops -- axis 1.

doc/PLAN-ATTRIBUTE-AXIS.md. The structured axis is a closed six-class vocabulary
and the word "red" has nowhere to go in a class count; the action axis embeds the
whole frame, and probes/RESULTS-ATTRIBUTE.md measured that at chance for
appearance. This is the third way in: one embedding per detected object, from its
crop, in an open vocabulary.

WHY A SEPARATE MODEL AT ALL

Measured, not assumed. Cosmos-Embed1 on the same crops scored mAP 0.405 against
0.190 for the whole frame, so cropping is the mechanism and the gate passed. It
is also a video-text model being handed a still, which is out of its training
distribution on the image side, and SigLIP 2 is trained for exactly this pairing:
an image and a short phrase about what is in it.

TORCH IS IMPORTED LAZILY

`tests/test_core_boundary.py` asserts `src.core` imports without torch, so a CLI
that only reads the database never pays for a 2 GB import. Every torch reference
here lives inside a function for that reason, as it does in `detect.py`.
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

DEFAULT_MODEL = "google/siglip2-so400m-patch16-naflex"
"""NaFlex, because the crops are not square.

Measured shape of a person on this footage: 77x165 px, so roughly 1:2. A
fixed-square variant either squashes that to 1:1 -- a body shape no encoder was
trained on -- or pads it with half a frame of grey. NaFlex keeps the native
aspect ratio and spends its patch budget on pixels that are actually there.

`siglip2-so400m-patch14-384` is the square alternative and is what VSS's 1152
dimensions correspond to; `tools/eval_attribute.py --siglip <id>` will run either.
"""


class AppearanceEmbedder:
    """Text and crops into one space, for open-vocabulary attribute search.

    Loaded once and reused. The crop path runs once per CONFIRMED track rather
    than per frame -- a ~100x reduction, and the reason the added GPU work is
    proportional to objects rather than to frames.
    """

    @staticmethod
    def attach(service, cfg) -> None:
        """Mount the appearance axis on a SearchService, if it can answer.

        Shared by the pipeline and the standalone search server, because the
        rule is the same in both and two copies would drift: attach only when
        the index actually holds embeddings. Loading a 400M encoder to answer
        nothing would report the capability as present and return empty
        results, which is the shape of failure this project keeps removing --
        available, and unable.
        """
        if not getattr(getattr(cfg, "cv", None), "appearance", False):
            return
        try:
            with service.connector.get(force=True).cursor() as cur:
                cur.execute("SELECT EXISTS ("
                            "SELECT 1 FROM clip_cv cv "
                            "JOIN clip_vectors c ON c.id = cv.clip_id "
                            "JOIN track_appearance ta ON ta.run_id = cv.run_id "
                            "AND ta.track_key = ANY(cv.track_ids) "
                            "WHERE ta.embedding IS NOT NULL)")
                embedded = bool(cur.fetchone()[0])
        except Exception as exc:                            # noqa: BLE001
            log.warning("appearance not mounted: %s", exc)
            return
        if not embedded:
            log.info("appearance enabled but nothing is embedded yet; "
                     "run tools.embed_appearance")
            return

        from .device import resolve

        device, dtype = resolve(getattr(cfg.model, "device", "auto"), "float16")
        try:
            service.appearance = AppearanceEmbedder(dtype=dtype, device=device)
            log.info("appearance axis attached to current indexed clips on %s", device)
        except Exception as exc:                            # noqa: BLE001
            log.warning("appearance encoder failed to load: %s", exc)

    # Use the same tested checkpoint and processor for query and crop encoding.
    _DEFAULT_REVISION = "cc24074f717b612951c2dead130904ab9b65a81e"

    def __init__(self, model_id: str = DEFAULT_MODEL, dtype: str = "float16",
                 device: str = "cuda") -> None:
        import torch
        from transformers import AutoModel, AutoProcessor

        self.model_id = model_id
        self.device = device
        self.dtype = getattr(torch, dtype)
        self._inference_lock = threading.Lock()
        log.info("loading %s (%s)", model_id, dtype)
        revision = self._DEFAULT_REVISION if model_id == DEFAULT_MODEL else None
        self.processor = AutoProcessor.from_pretrained(model_id, revision=revision)
        self.model = AutoModel.from_pretrained(
            model_id, revision=revision, dtype=self.dtype).to(device).eval()
        self.dim = int(self.model.config.text_config.hidden_size)

    def embed_images(self, images) -> "object":
        """PIL images -> (N, D) float32, L2-normalised.

        Normalised here rather than at the call site, like `Embedder` does, so a
        cosine is a dot product everywhere downstream and no caller can forget.
        """
        import torch
        import torch.nn.functional as F

        with self._inference_lock:
            batch = self.processor(images=list(images), return_tensors="pt")
            batch = {k: v.to(self.device) for k, v in batch.items()}
            if "pixel_values" in batch:
                batch["pixel_values"] = batch["pixel_values"].to(self.dtype)
            with torch.no_grad():
                feats = self.model.get_image_features(**batch)
            return F.normalize(feats.float(), dim=-1)

    def embed_texts(self, texts: list[str]) -> "object":
        """Short phrases -> (N, D) float32, L2-normalised.

        `padding="max_length"` is not a detail: SigLIP was trained with a fixed
        64-token text length and the released checkpoints expect it. Padding to
        the longest item in the batch instead silently changes the embedding, so
        the same query scores differently depending on what it was batched with.
        """
        import torch
        import torch.nn.functional as F

        with self._inference_lock:
            batch = self.processor(text=list(texts), padding="max_length",
                                   max_length=64, truncation=True, return_tensors="pt")
            batch = {k: v.to(self.device) for k, v in batch.items()}
            with torch.no_grad():
                feats = self.model.get_text_features(**batch)
            return F.normalize(feats.float(), dim=-1)

    def close(self) -> None:
        self.model = None
        self.processor = None
