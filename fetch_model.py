import hashlib
from pathlib import Path
from urllib.request import urlopen


MODEL_URL = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
             "models/object_detection_yolox/object_detection_yolox_2022nov.onnx")
MODEL_SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
MODEL_PATH = Path(__file__).resolve().parent / "models" / "yolox.onnx"


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def fetch_model():
    if MODEL_PATH.exists() and digest(MODEL_PATH) == MODEL_SHA256:
        print(f"Verified {MODEL_PATH}")
        return
    MODEL_PATH.parent.mkdir(exist_ok=True)
    pending = MODEL_PATH.with_suffix(".part")
    try:
        with urlopen(MODEL_URL, timeout=45) as response, pending.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        if digest(pending) != MODEL_SHA256:
            raise RuntimeError("Downloaded model checksum differs from the verified OpenCV Zoo release")
        pending.replace(MODEL_PATH)
    finally:
        pending.unlink(missing_ok=True)
    print(f"Installed {MODEL_PATH}")


if __name__ == "__main__":
    fetch_model()
