from .errors import CoreError


def appearance_score(vector, query):
    """Match normal appearance retrieval's halfvec inner-product precision.

    The encoder outputs unit vectors. Quantizing both operands to halfvec is
    the same storage/query boundary used by AppearanceLeg, rather than a
    separately normalized cosine that can disagree at the cutoff.
    """
    import numpy as np
    if len(vector) != len(query) or not vector:
        raise CoreError('Appearance embedding dimensions changed.')
    a = np.asarray(vector, dtype=np.float32)
    b = np.asarray(query, dtype=np.float32)
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        raise CoreError('Appearance encoder returned non-finite values.')
    if abs(float(np.linalg.norm(a)) - 1) > 1e-3 or abs(float(np.linalg.norm(b)) - 1) > 1e-3:
        raise CoreError('Appearance embeddings must be normalized, as in indexed search.')
    return float(np.dot(a.astype(np.float16).astype(np.float32),
                        b.astype(np.float16).astype(np.float32)))
