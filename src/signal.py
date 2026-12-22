import cv2
import numpy as np


def snap_signal(frame, loose_roi, detector):
    """
    Given a loose normalised ROI drawn by the user, crop that region,
    run YOLO restricted to class 9 (traffic light), and return the
    tightest confident bounding box found — in normalised frame coords.
    Falls back to the original loose ROI if nothing is found.
    """
    h, w = frame.shape[:2]

    rx1 = int(loose_roi["x1"] * w)
    ry1 = int(loose_roi["y1"] * h)
    rx2 = int(loose_roi["x2"] * w)
    ry2 = int(loose_roi["y2"] * h)

    # clamp to frame bounds
    rx1 = max(0, rx1);  ry1 = max(0, ry1)
    rx2 = min(w, rx2);  ry2 = min(h, ry2)

    crop = frame[ry1:ry2, rx1:rx2]

    if crop.size == 0:
        return loose_roi

    # upscale tiny crops so YOLO has enough pixels to work with
    crop_h, crop_w = crop.shape[:2]
    scale = 1.0
    if crop_h < 100 or crop_w < 100:
        scale = max(100 / crop_h, 100 / crop_w)
        crop  = cv2.resize(
            crop,
            (int(crop_w * scale), int(crop_h * scale)),
            interpolation=cv2.INTER_LINEAR,
        )

    candidates = detector.predict(crop, (9,))
    if not len(candidates) or candidates.confidence.max() < 0.35:
        return loose_roi
    best_box = candidates.xyxy[int(candidates.confidence.argmax())]

    # convert crop-local coords → full-frame normalised coords
    bx1, by1, bx2, by2 = best_box

    # undo upscale
    bx1 /= scale;  by1 /= scale
    bx2 /= scale;  by2 /= scale

    # small padding so the bulb edges are not clipped
    pad    = 5
    abs_x1 = max(0, rx1 + int(bx1) - pad)
    abs_y1 = max(0, ry1 + int(by1) - pad)
    abs_x2 = min(w, rx1 + int(bx2) + pad)
    abs_y2 = min(h, ry1 + int(by2) + pad)

    tight_roi = {
        "x1": abs_x1 / w,
        "y1": abs_y1 / h,
        "x2": abs_x2 / w,
        "y2": abs_y2 / h,
    }


    return tight_roi


# ---------------- RED LIGHT DETECTION ----------------

def is_light_red(frame, bbox):
    """
    Determine whether the traffic light inside `bbox` is red.
    Robust to low-resolution / compressed signals.
    """
    x1, y1, x2, y2 = map(int, bbox)

    roi = frame[max(0, y1):min(frame.shape[0], y2),
                max(0, x1):min(frame.shape[1], x2)]

    if roi.size == 0:
        return False

    # upscale tiny ROIs so colour analysis has enough pixels
    roi_h, roi_w = roi.shape[:2]
    if roi_h < 60 or roi_w < 30:
        scale = max(60 / roi_h, 30 / roi_w)
        roi   = cv2.resize(
            roi,
            (int(roi_w * scale), int(roi_h * scale)),
            interpolation=cv2.INTER_LINEAR,
        )
        roi_h, roi_w = roi.shape[:2]

    # focus on top 40 % — where the red bulb lives
    top_zone = roi[0:int(roi_h * 0.40), :]

    # colour analysis
    blurred = cv2.GaussianBlur(top_zone, (3, 3), 0)
    hsv     = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)

    # relaxed saturation (40) and value (80) handle
    # washed-out / compressed / low-res signals
    red1        = cv2.inRange(hsv, np.array([0,   40,  80]),
                                   np.array([12, 255, 255]))
    red2        = cv2.inRange(hsv, np.array([155, 40,  80]),
                                   np.array([180, 255, 255]))
    red_mask    = cv2.bitwise_or(red1, red2)

    yellow_mask = cv2.inRange(hsv, np.array([15, 40,  80]),
                                   np.array([40, 255, 255]))
    green_mask  = cv2.inRange(hsv, np.array([45, 40,  80]),
                                   np.array([90, 255, 255]))

    red_pixels    = cv2.countNonZero(red_mask)
    yellow_pixels = cv2.countNonZero(yellow_mask)
    green_pixels  = cv2.countNonZero(green_mask)

    # dynamic threshold: at least 3 % of top-zone area must be red
    zone_area      = top_zone.shape[0] * top_zone.shape[1]
    min_red_pixels = max(6, int(zone_area * 0.03))

    return (
        red_pixels >= min_red_pixels
        and red_pixels > yellow_pixels
        and red_pixels > green_pixels
    )
