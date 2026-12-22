"""Cached query images, separate from the indexed object-crop corpus."""
from __future__ import annotations

import hashlib
import io
import logging
import struct
import threading
from uuid import uuid4

from .errors import CoreError, NotFound, SearchError, Unavailable

log = logging.getLogger(__name__)

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 20_000_000
CLEANUP_BATCH = 256
CLEANUP_INTERVAL_SECONDS = 60


class ImageTooLarge(SearchError):
    """A query image exceeds its upload or decoded-pixel budget."""


class IncompatibleImage(CoreError):
    """The reference and the indexed crops use different embedding spaces."""


def decode_image(data: bytes, *, label: str = "appearance"):
    """Decode bounded still image bytes without trusting names or MIME types.

    The pixel budget is checked from the header before any pixel is decoded,
    and Pillow's own DecompressionBombError covers headers far beyond it. No
    warning filter is changed: this runs in threadpool workers, and the
    warnings filters are process-wide.
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    title = "Appearance" if label == "appearance" else label
    if len(data) > MAX_BYTES:
        raise ImageTooLarge(f"{title} images must be at most 5 MiB.")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ImageTooLarge(f"{title} images must be at most 20 megapixels.")
            if image.format == "MPO":
                # A camera JPEG with multi-picture data: the first picture is the
                # photo itself, and the rest are previews or a second view.
                image.seek(0)
            elif image.format not in {"JPEG", "PNG"} or getattr(image, "n_frames", 1) != 1:
                raise SearchError("Choose one still JPEG or PNG image.")
            image.load()
            return ImageOps.exif_transpose(image).convert("RGB")
    except Image.DecompressionBombError as exc:
        raise ImageTooLarge(f"{title} image has too many pixels.") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise SearchError(f"The {label} image could not be decoded.") from exc


def checked_vector(value, dimension: int):
    import numpy as np

    vector = np.asarray(value, dtype=np.float32)
    if (vector.shape != (dimension,) or not np.isfinite(vector).all()
            or not np.isclose(np.linalg.norm(vector), 1.0, atol=1e-4)):
        raise IncompatibleImage("Appearance image vector is not compatible with the encoder.")
    return vector


def encoder_identity(encoder) -> str:
    """Pin the processor and checkpoint revision as well as the model name."""
    import json

    processor = encoder.processor.image_processor.to_dict()
    revision = getattr(encoder.model.config, "_commit_hash", None)
    payload = json.dumps([encoder.model_id, revision, processor], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def preview_bytes(image) -> bytes:
    """The display copy: at most 1280 px, JPEG, and none of the source's metadata.

    Comments, EXIF (camera, GPS), XMP and ICC profiles are dropped, so what is
    stored and served back is pixels only.
    """
    image = image.copy()
    image.thumbnail((1280, 1280))
    image.info = {}
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=85)
    return output.getvalue()


def image_hash(image) -> bytes:
    """Key the original RGB pixels, not the resized display copy."""
    digest = hashlib.sha256(struct.pack(">II", *image.size))
    digest.update(image.tobytes())
    return digest.digest()


class AppearanceReferences:
    """Saved query images. Index compatibility is the search service's rule."""

    def __init__(self, service, *, ttl_seconds: int, max_bytes: int):
        self.service = service
        self.ttl_seconds = ttl_seconds
        self.max_bytes = max_bytes
        self._stop_cleanup = threading.Event()
        self._cleanup_thread: threading.Thread | None = None

    def maintain(self, conn) -> int:
        """Activate legacy entries, trim a reduced budget and remove a batch."""
        return conn.execute(
            "SELECT appearance_query_cache_maintain(make_interval(secs => %s::integer), %s::bigint, %s::integer)",
            (self.ttl_seconds, self.max_bytes, CLEANUP_BATCH),
        ).fetchone()[0]

    def start_cleanup(self) -> None:
        if self._cleanup_thread is not None:
            return
        self._stop_cleanup.clear()
        backlog = self._maintain_available()
        self._cleanup_thread = threading.Thread(
            target=self._run_cleanup, args=(backlog,), name="appearance-cache-cleanup", daemon=True)
        self._cleanup_thread.start()

    def stop_cleanup(self) -> None:
        thread = self._cleanup_thread
        if thread is not None:
            self._stop_cleanup.set()
            thread.join()
            self._cleanup_thread = None

    def _run_cleanup(self, backlog: bool) -> None:
        while not self._stop_cleanup.wait(1 if backlog else CLEANUP_INTERVAL_SECONDS):
            backlog = self._maintain_available()

    def _maintain_available(self) -> bool:
        try:
            # A deadline bounds lock waits and shutdown even during a large sweep.
            import psycopg

            with psycopg.connect(
                self.service.connector.dsn, autocommit=True, connect_timeout=5,
                options="-c statement_timeout=10000",
            ) as conn:
                return self.maintain(conn) == CLEANUP_BATCH
        except Exception:
            log.warning("Appearance cache cleanup failed. Check the database and cache migration.",
                        exc_info=True)
            return False

    def connection(self):
        return self.service._conn()

    def encoder(self):
        if self.service.appearance is None:
            raise Unavailable("No appearance encoder is available.")
        return self.service.appearance

    def save(self, data: bytes) -> dict:
        image = decode_image(data)
        encoder = self.encoder()
        conn = self.connection()
        self.service._check_appearance_index(conn)
        identity, digest = encoder_identity(encoder), image_hash(image)
        try:
            existing = conn.execute(
                "SELECT appearance_query_cache_reuse(%s, %s, %s, make_interval(secs => %s::integer))",
                (digest, encoder.model_id, identity, self.ttl_seconds),
            ).fetchone()[0]
        except Exception as exc:
            log.exception("appearance reference reuse failed")
            raise Unavailable("Appearance references could not be saved. Check the database migration.") from exc
        if existing is not None:
            return self.metadata(existing)
        try:
            # Fresh output that is not a unit vector of the right size is an
            # encoder fault, not an incompatible reference.
            vector = checked_vector(encoder.embed_images([image]).cpu().numpy()[0], encoder.dim)
        except Exception as exc:
            log.exception("appearance image could not be encoded")
            raise Unavailable("The appearance image could not be encoded.") from exc
        # Encoding sees the original decoded image; only the display copy is reduced.
        preview = preview_bytes(image)
        if len(preview) + vector.nbytes > self.max_bytes:
            raise ImageTooLarge("The image reference exceeds the configured cache size.")
        try:
            ref = conn.execute(
                "SELECT appearance_query_cache_admit(%s, %s, %s::real[], %s, %s, %s, "
                "make_interval(secs => %s::integer), %s::bigint)",
                (uuid4(), preview, vector.tolist(), encoder.model_id, identity,
                 digest, self.ttl_seconds, self.max_bytes),
            ).fetchone()[0]
        except Exception as exc:
            log.exception("appearance reference could not be saved")
            raise Unavailable("The appearance reference could not be saved.") from exc
        return self.metadata(ref)

    @staticmethod
    def metadata(ref) -> dict:
        # The preview is always GET /search/appearance-images/{id}/image, and
        # the web reaches it through its /api proxy, so only the id is returned.
        return {"id": str(ref)}

    def image(self, ref) -> bytes:
        """The sanitized preview, read only when a preview is delivered."""
        row = self._read("SELECT image FROM appearance_queries WHERE id = %s", ref, self.connection())
        return bytes(row[0])

    def record(self, ref, conn=None):
        """Vector and identity, without the preview bytes ranking never needs."""
        return self._read(
            "SELECT embedding, model_id, encoder_identity FROM appearance_queries WHERE id = %s",
            ref, conn or self.connection())

    @staticmethod
    def _read(sql, ref, conn):
        try:
            row = conn.execute(sql + " AND expires_at > statement_timestamp()", (ref,)).fetchone()
        except Exception as exc:
            log.exception("appearance reference %s could not be read", ref)
            raise Unavailable("Appearance references could not be read. Check the database migration.") from exc
        if row is None:
            raise NotFound("Appearance image reference is unavailable. Upload the image again.")
        return row

    def vector(self, ref, conn=None, *, renew: bool = False):
        """Diagnostics read the vector. An executed search also renews its deadline."""
        encoder = self.encoder()
        conn = conn or self.connection()
        embedding, model_id, identity = self.record(ref, conn)
        if model_id != encoder.model_id or identity != encoder_identity(encoder):
            log.warning("appearance reference %s was made by %s, not %s", ref, model_id, encoder.model_id)
            raise IncompatibleImage("Appearance image uses a different model. Upload it again.")
        self.service._check_appearance_index(conn)
        vector = checked_vector(embedding, encoder.dim)
        if renew:
            # The vector is immutable. The database rechecks that the same ID
            # is live after taking its lock, closing the read/eviction race.
            try:
                renewed = conn.execute(
                    "SELECT appearance_query_cache_renew(%s, make_interval(secs => %s::integer))",
                    (ref, self.ttl_seconds),
                ).fetchone()[0]
            except Exception as exc:
                log.exception("appearance reference renewal failed")
                raise Unavailable("The appearance image reference could not be renewed.") from exc
            if renewed is None:
                raise NotFound("Appearance image reference is unavailable. Upload the image again.")
            return checked_vector(renewed, encoder.dim)
        return vector
