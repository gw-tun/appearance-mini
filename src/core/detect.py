from .detector import detector_input_width


def _keep_best_crops(tracks, detections, item) -> None:
    """Keep each track's largest sighting, cropped from the full-resolution frame.

    Runs on the detector thread and stays on the GPU until a crop actually
    replaces the incumbent, so an object that never gets bigger costs one
    comparison per frame and no copy.
    """
    by_id = {t.track_id: t for t in tracks}
    h, w = item.full.shape[-2:]
    for det in detections:
        track = by_id.get(det.track_id)
        if track is None:
            continue
        x0, y0, x1, y1 = det.bbox
        # round, not int: a normalised box of 0.50 - 0.40 is 0.0999... in
        # float, so truncation calls a 108px person 107 and biases every crop
        # height down by up to a pixel. `crop_px` is compared against thresholds
        # and bucketed in evaluations, so the bias would be systematic.
        px = round((y1 - y0) * h)
        if px <= track.best_px:
            continue
        a, b = max(int(x0 * w), 0), max(int(y0 * h), 0)
        c, d = min(int(x1 * w), w), min(int(y1 * h), h)
        if c - a < 4 or d - b < 4:
            continue
        track.best_crop = item.full[:, b:d, a:c].to("cpu").numpy()
        track.best_px = px
        track.best_pts = item.pts


def _resize(frame, size: int):
    """(3, H, W) uint8 cuda -> (3, size, W') uint8 cuda, aspect preserved.

    `size` is the target HEIGHT; the width follows from the source aspect.
    Squeezing 1920x1080 into a square made every person half again as wide as
    they are, which is not a shape a COCO detector has ever been shown.

    On the decoder thread and on the GPU. This is the whole reason the queue is
    bounded in megabytes rather than gigabytes: 1080p is 5.9 MiB a frame and
    640x1138 is 2.2 MiB.
    """
    import torch
    import torch.nn.functional as F

    h, w = frame.shape[-2:]
    out_w = detector_input_width(w, h, size)
    small = F.interpolate(frame.unsqueeze(0).float(), size=(size, out_w),
                          mode="bilinear", align_corners=False, antialias=True)
    small = small.squeeze(0).round().clamp(0, 255).to(torch.uint8)
    return small, (w / out_w, h / size)
