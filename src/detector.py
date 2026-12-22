import cv2
import numpy as np
import supervision as sv


INPUT_SIZE = 640
VEHICLE_CLASSES = (2, 3, 5, 7)


class Detector:
    def __init__(self, model_path, fps):
        self.net = cv2.dnn.readNetFromONNX(str(model_path))
        self.tracker = sv.ByteTrack(frame_rate=round(fps), track_activation_threshold=0.35)
        grid = []
        stride = []
        for step in (8, 16, 32):
            y, x = np.indices((INPUT_SIZE // step, INPUT_SIZE // step))
            grid.append(np.column_stack((x.ravel(), y.ravel())))
            stride.append(np.full((x.size, 1), step))
        self.grid = np.concatenate(grid).astype(np.float32)
        self.stride = np.concatenate(stride).astype(np.float32)

    def predict(self, frame, class_ids):
        height, width = frame.shape[:2]
        scale = INPUT_SIZE / max(height, width)
        scaled_width = max(1, round(width * scale))
        scaled_height = max(1, round(height * scale))
        padded = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, np.uint8)
        padded[:scaled_height, :scaled_width] = cv2.resize(frame, (scaled_width, scaled_height))
        self.net.setInput(cv2.dnn.blobFromImage(padded, swapRB=True))
        output = self.net.forward()[0]
        classes = output[:, 5:].argmax(axis=1)
        scores = output[:, 4] * output[np.arange(len(classes)), 5 + classes]
        chosen = np.isin(classes, class_ids) & (scores >= 0.2)
        if not chosen.any():
            return sv.Detections.empty()
        centers = (output[chosen, :2] + self.grid[chosen]) * self.stride[chosen] / scale
        sizes = np.exp(output[chosen, 2:4]) * self.stride[chosen] / scale
        top_left = centers - sizes / 2
        classes = classes[chosen]
        scores = scores[chosen]
        keep = cv2.dnn.NMSBoxesBatched(np.column_stack((top_left, sizes)).tolist(),
                                       scores.tolist(), classes.tolist(), 0.2, 0.5)
        keep = np.asarray(keep, dtype=int).ravel()
        boxes = np.column_stack((top_left, top_left + sizes))[keep]
        boxes[:, (0, 2)] = boxes[:, (0, 2)].clip(0, width - 1)
        boxes[:, (1, 3)] = boxes[:, (1, 3)].clip(0, height - 1)
        valid = ((boxes[:, 2:] - boxes[:, :2]) >= 4).all(axis=1)
        return sv.Detections(xyxy=boxes[valid], confidence=scores[keep][valid], class_id=classes[keep][valid])

    def track(self, frame):
        detections = self.tracker.update_with_detections(self.predict(frame, VEHICLE_CLASSES))
        if detections.tracker_id is None:
            return ()
        return zip(detections.tracker_id.tolist(), detections.xyxy.astype(int).tolist())
