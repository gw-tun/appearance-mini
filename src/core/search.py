import numpy as np


def _pca(x, dims: int):
    """Project rows of `x` onto their first `dims` principal components.

    PCA and not UMAP or t-SNE, for one reason that outweighs the prettier
    clusters those produce: it is linear and deterministic. The same clips
    give the same picture every time, the axes mean a fixed direction in the
    embedding space rather than a shape the algorithm negotiated, and the
    fraction of variance kept is a number that can be reported. A neighbour
    embedding would draw tighter blobs and could not say what any of them are.

    Returned with the explained-variance ratio because a 768-dimensional
    cloud flattened to two axes usually keeps very little of it, and a
    scatter that does not say so invites reading adjacency as similarity.
    """
    centred = x - x.mean(axis=0, keepdims=True)
    # Economy SVD: rows are samples, so V's rows are the components. Cheaper
    # than forming the 768x768 covariance and eigendecomposing it, and better
    # conditioned.
    _, sigma, vt = np.linalg.svd(centred, full_matrices=False)
    k = min(dims, vt.shape[0])
    coords = centred @ vt[:k].T
    total = float((sigma ** 2).sum())
    ratios = [float(v) for v in (sigma[:k] ** 2 / total)] if total > 0 else []
    if coords.shape[1] < dims:
        # Fewer samples than axes asked for. Pad rather than return a shorter
        # tuple: the caller asked for a 3-D map and gets one, flat.
        coords = np.pad(coords, ((0, 0), (0, dims - coords.shape[1])))
        ratios = ratios + [0.0] * (dims - len(ratios))
    return coords, ratios
