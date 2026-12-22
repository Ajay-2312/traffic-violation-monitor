import hmac
import io
import os
from collections.abc import Mapping
from pathlib import Path
from threading import RLock
from uuid import uuid4

import cv2
import numpy as np
from flask import Flask, Response, abort, jsonify, request, send_from_directory
from flask_cors import CORS
from PIL import Image, UnidentifiedImageError

from src.monitor import Monitor, preview_frame
from src.storage import Store
from src.violation import signed_distance


BASE_DIR = Path(__file__).resolve().parent
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
DIRECTIONS = {"bottom-to-top", "top-to-bottom", "left-to-right", "right-to-left"}


def coordinates(data, fields):
    if not isinstance(data, dict):
        abort(400, "Expected coordinates between 0 and 1")
    point = {key: data.get(key) for key in fields}
    if not all(type(value) in (int, float) and 0 <= value <= 1 for value in point.values()):
        abort(400, "Expected coordinates between 0 and 1")
    return point


def calibration_line(data, direction):
    if not isinstance(data, dict):
        abort(400, "Draw both endpoints of each enabled line")
    p1 = coordinates(data.get("p1"), ("x", "y"))
    p2 = coordinates(data.get("p2"), ("x", "y"))
    axis = "x" if direction in ("top-to-bottom", "bottom-to-top") else "y"
    if abs(p1[axis] - p2[axis]) < 0.01:
        abort(400, "Draw each line across the direction of travel")
    return {"p1": p1, "p2": p2}


def calibration_box(data):
    box = coordinates(data, ("x1", "y1", "x2", "y2"))
    if box["x2"] - box["x1"] < 0.003 or box["y2"] - box["y1"] < 0.003:
        abort(400, "Draw a box with visible width and height")
    return box


def calibration_speed(data, direction):
    if not isinstance(data, dict):
        abort(400, "Expected speeding calibration")
    entry = calibration_line(data.get("entry"), direction)
    exit_line = calibration_line(data.get("exit"), direction)
    for point in exit_line.values():
        if signed_distance((point["x"], point["y"]), entry, direction) <= 0.002:
            abort(400, "Draw the speed exit line downstream of the entry line")
    distance = data.get("distance_m")
    limit = data.get("limit_kmh")
    if not (type(distance) in (int, float) and 0.1 <= distance <= 1000):
        abort(400, "Enter a measured distance between 0.1 and 1000 metres")
    if not (type(limit) in (int, float) and 1 <= limit <= 300):
        abort(400, "Enter a speed limit between 1 and 300 km/h")
    return {"entry": entry, "exit": exit_line, "distance_m": distance, "limit_kmh": limit}


def create_app(data_dir=None):
    app = Flask(__name__, static_folder=None)
    data_dir = Path(data_dir or os.getenv("DATA_DIR", BASE_DIR / "data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    uploads = data_dir / "uploads"
    uploads.mkdir(exist_ok=True)
    for stale_upload in uploads.iterdir():
        if stale_upload.is_file() and len(stale_upload.stem) == 32 and stale_upload.suffix in VIDEO_EXTENSIONS:
            stale_upload.unlink()
    video_dir = BASE_DIR / "dataset" / "videos"
    model_path = Path(os.getenv("MODEL_PATH", BASE_DIR / "models" / "yolox.onnx")).resolve()
    operator_key = os.getenv("TRAFFIC_ACCESS_KEY", "")
    origin = os.getenv("FRONTEND_ORIGIN", "").rstrip("/")
    railway = bool(os.getenv("RAILWAY_ENVIRONMENT_ID"))
    hosted = bool(origin or railway)
    camera_url = os.getenv("CAMERA_RTSP_URL", "")
    if camera_url and not camera_url.lower().startswith(("rtsp://", "rtsps://")):
        raise ValueError("CAMERA_RTSP_URL must use RTSP or RTSPS")
    if hosted and len(operator_key) < 24:
        raise ValueError("Set a private TRAFFIC_ACCESS_KEY of at least 24 characters for hosting")
    if railway and not os.getenv("DATABASE_URL"):
        raise ValueError("Set DATABASE_URL to the TiDB Cloud database before deploying on Railway")
    store = Store(data_dir)
    if origin:
        CORS(app, resources={r"/api/.*": {"origins": [origin]}},
             allow_headers=["Authorization", "Content-Type"])
    if not hosted:
        app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1", "[::1]"]
    app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "100")) * 1024 ** 2
    manager_lock = RLock()
    active = None

    @app.before_request
    def protect_api():
        if not request.path.startswith("/api/") or request.method == "OPTIONS":
            return
        incoming_origin = request.headers.get("Origin")
        if incoming_origin and incoming_origin not in {origin, request.host_url.rstrip("/")}:
            abort(403, "This origin cannot access the monitor")
        if operator_key:
            key = request.headers.get("Authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(key.encode(), operator_key.encode()):
                abort(401, "Enter the monitor access key")

    @app.after_request
    def prevent_api_cache(response):
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    def api_error(error):
        return jsonify(error=error.description), error.code

    @app.get("/")
    def index():
        return send_from_directory(BASE_DIR / "frontend", "index.html")

    @app.get("/assets/<path:filename>")
    def assets(filename):
        return send_from_directory(BASE_DIR / "frontend" / "assets", filename)

    @app.get("/healthz")
    def health():
        return jsonify(status="ok")

    def sample_names():
        return sorted(path.name for path in video_dir.glob("*")
                      if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS)

    def get_active(run_id):
        current = active
        if current is None or current.id != run_id:
            abort(404, "This source is no longer active")
        return current

    @app.get("/api/sources")
    def sources():
        return jsonify(samples=sample_names(), rtsp=bool(camera_url), model_ready=model_path.is_file())

    @app.post("/api/runs")
    def select_source():
        nonlocal active
        with manager_lock:
            if active is not None and active.status == "running":
                abort(409, "Stop the current run before selecting another source")

            run_id = uuid4().hex
            data = request.form if request.mimetype == "multipart/form-data" else request.get_json()
            if not isinstance(data, Mapping):
                abort(400, "Expected a video source")
            kind = data.get("kind")
            path = None
            if kind == "upload":
                video = request.files.get("video")
                if not video or not video.filename:
                    abort(400, "Choose a video to upload")
                filename = Path(video.filename.replace(chr(92), "/")).name
                extension = Path(filename).suffix.lower()
                if extension not in VIDEO_EXTENSIONS:
                    abort(400, "Choose an MP4, MOV, AVI, MKV or WebM video")
                path = uploads / (run_id + extension)
                source = filename[:255]
            elif kind == "sample":
                source = data.get("name")
                if source not in sample_names():
                    abort(404, "Sample video was not found")
                path = video_dir / source
            elif kind == "webcam":
                source = "Browser camera"
            elif kind == "rtsp" and camera_url:
                source = "Configured IP camera"
                path = camera_url
            else:
                abort(400, "Choose an available source")
            try:
                if kind == "upload":
                    video.save(path)
                preview = preview_frame(path, live=kind == "rtsp") if path else None
                if path and preview is None:
                    abort(400, "Could not read a frame from the video source")
                if active is not None:
                    previous = active
                    was_ready = previous.status == "ready"
                    previous.stop()
                    if was_ready and previous.kind == "upload":
                        previous.path.unlink(missing_ok=True)
                current = Monitor(run_id, kind, source, path, preview, store, model_path)
                store.create_run(run_id, source, kind)
                active = current
            except Exception:
                if kind == "upload":
                    path.unlink(missing_ok=True)
                raise
            return jsonify(active.state()), 201

    @app.get("/api/runs")
    def list_runs():
        return jsonify(runs=store.runs(), active=active.state() if active else None)

    @app.get("/api/runs/<run_id>")
    def run_state(run_id):
        return jsonify(get_active(run_id).state())

    @app.put("/api/runs/<run_id>/settings")
    def settings(run_id):
        current = get_active(run_id)
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400, "Expected calibration settings")
        direction = data.get("direction")
        if not isinstance(direction, str) or direction not in DIRECTIONS:
            abort(400, "Choose a valid crossing direction")
        line = calibration_line(data, direction)
        roi = calibration_box(data.get("roi"))
        speed = calibration_speed(data["speed"], direction) if data.get("speed") is not None else None
        zone = calibration_box(data["zone"]) if data.get("zone") is not None else None
        with current.lock:
            if current.status != "ready":
                abort(409, "Calibration can only change before detection starts")
            current.line = {**line, "direction": direction}
            current.roi = roi
            current.speed = speed
            current.zone = zone
        return jsonify(current.state())

    @app.post("/api/runs/<run_id>/start")
    def start(run_id):
        with manager_lock:
            current = get_active(run_id)
            with current.lock:
                if current.status != "ready" or current.roi is None or current.frame is None:
                    abort(409, "Preview the source and calibrate the line and signal first")
                if not model_path.is_file():
                    abort(409, "The YOLOX model is missing on the backend")
                current.start()
                return jsonify(current.state())

    @app.post("/api/runs/<run_id>/stop")
    def stop(run_id):
        with manager_lock:
            current = get_active(run_id)
            with current.lock:
                was_ready = current.status == "ready"
                current.stop()
                if was_ready and current.kind == "upload":
                    current.path.unlink(missing_ok=True)
                return jsonify(current.state())

    @app.get("/api/runs/<run_id>/frame")
    def latest_frame(run_id):
        current = get_active(run_id)
        with current.lock:
            frame = current.frame
        return Response(frame, mimetype="image/jpeg") if frame else Response(status=204)

    @app.post("/api/runs/<run_id>/camera-frame")
    def camera_frame(run_id):
        current = get_active(run_id)
        if current.kind != "webcam":
            abort(409, "This run does not use a browser camera")
        request.max_content_length = 512 * 1024
        payload = request.get_data()
        try:
            with Image.open(io.BytesIO(payload), formats=["JPEG"]) as photo:
                if photo.width > 1280 or photo.height > 720:
                    abort(400, "Resize the camera frame to fit within 1280 × 720")
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
            abort(400, "Expected a readable JPEG camera frame")
        frame = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            abort(400, "Invalid JPEG camera frame")
        output = current.webcam_frame(frame)
        if output is None:
            abort(409, "The camera run has ended")
        return Response(output, mimetype="image/jpeg")

    @app.get("/api/runs/<run_id>/events")
    def events(run_id):
        return jsonify(store.events(run_id, request.args.get("before", type=int)))

    @app.get("/api/events/<int:event_id>/evidence")
    def evidence(event_id):
        snapshot = store.evidence(event_id)
        if snapshot is None:
            abort(404, "Evidence was not found")
        return Response(snapshot, mimetype="image/jpeg")

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), threaded=True)
