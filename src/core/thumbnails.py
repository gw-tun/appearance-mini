from .errors import CoreError


class NoRecording(CoreError):
    """There is nothing to extract from.

    Distinct from NotFound on purpose: the clip exists, it was simply captured
    from a live source with no recording behind it, or its file has since been
    removed. The UI has to tell that apart from "still rendering", so this maps
    to 204, not 404.
    """


class Busy(CoreError):
    """The extraction queue is full. HTTP: 503 with Retry-After."""
