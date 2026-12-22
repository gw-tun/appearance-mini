"""HTTP error mapping and bounded multipart reference uploads."""
from fastapi import HTTPException, Request

from ..core.appearance_references import ImageTooLarge, IncompatibleImage, MAX_BYTES
from ..core.errors import CoreError, NotFound, SearchError, Unavailable
from ..core.thumbnails import Busy


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, ImageTooLarge):
        return HTTPException(413, str(exc))
    if isinstance(exc, IncompatibleImage):
        return HTTPException(409, str(exc))
    if isinstance(exc, NotFound):
        return HTTPException(404, str(exc))
    if isinstance(exc, Unavailable):
        return HTTPException(503, str(exc))
    if isinstance(exc, Busy):
        return HTTPException(503, str(exc), headers={"Retry-After": "2"})
    return HTTPException(400, str(exc))


async def _save_image(request: Request, save, label: str):
    from starlette.concurrency import run_in_threadpool
    from starlette.formparsers import MultiPartException, MultiPartParser
    from starlette.datastructures import UploadFile as FormUpload

    # Without a multipart boundary the parser fails with a KeyError, a 500.
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(400, f"Choose exactly one {label.lower()} image.")
    form = None
    try:
        # Bound the complete multipart body before the parser can spool files.
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > MAX_BYTES + 65536:
                raise ImageTooLarge(f"{label} images must be at most 5 MiB.")
            payload.extend(chunk)

        async def body():
            yield bytes(payload)

        form = await MultiPartParser(request.headers, body(), max_files=2, max_fields=0).parse()
        parts = form.multi_items()
        if len(parts) != 1 or parts[0][0] != "image" or not isinstance(parts[0][1], FormUpload):
            raise SearchError(f"Choose exactly one {label.lower()} image.")
        data = await parts[0][1].read(MAX_BYTES + 1)
        return await run_in_threadpool(save, data)
    except MultiPartException as exc:
        raise HTTPException(400, f"Choose exactly one {label.lower()} image.") from exc
    except CoreError as exc:
        raise _fail(exc) from exc
    finally:
        if form is not None:
            await form.close()
