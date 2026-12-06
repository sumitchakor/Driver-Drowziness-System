"""Face and eye analysis.

For every frame:
  1. find the driver's face (OpenCV Haar cascade, fast enough for a Raspberry Pi 3)
  2. find 68 facial landmarks (OpenCV Facemark LBF, or dlib if it is installed)
  3. compute the Eye Aspect Ratio (EAR) of both eyes:
         EAR = (|p2 - p6| + |p3 - p5|) / (2 |p1 - p4|)
     open eye ~ 0.25 - 0.35, closed eye < ~0.2

If no landmark model is available it falls back to Haar eye detection
(eyes found = open, no eyes found = closed), which is less accurate.
"""
import os
from dataclasses import dataclass, field

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.path.join(HERE, "models")
LBF_MODEL = os.path.join(MODELS, "lbfmodel.yaml")
DLIB_MODEL = os.path.join(MODELS, "shape_predictor_68_face_landmarks.dat")
FACE_CASCADE = os.path.join(MODELS, "haarcascade_frontalface_default.xml")
EYE_CASCADE = os.path.join(MODELS, "haarcascade_eye.xml")

# 68-point landmark indices (same numbering for dlib and OpenCV LBF)
RIGHT_EYE = slice(36, 42)
LEFT_EYE = slice(42, 48)


def eye_aspect_ratio(eye):
    """eye: 6 (x, y) points p1..p6."""
    eye = np.asarray(eye, dtype=float)
    a = np.linalg.norm(eye[1] - eye[5])     # |p2 - p6|
    b = np.linalg.norm(eye[2] - eye[4])     # |p3 - p5|
    c = np.linalg.norm(eye[0] - eye[3])     # |p1 - p4|
    return float((a + b) / (2.0 * c)) if c > 0 else 0.0


@dataclass
class FrameResult:
    face: tuple = None            # (x, y, w, h) or None when no face is found
    ear: float = None             # average EAR of both eyes (landmark backends)
    eyes_closed: bool = None      # direct answer (Haar-eye backend only)
    landmarks: np.ndarray = None
    eye_boxes: list = field(default_factory=list)


class EyeDetector:
    def __init__(self, backend="auto", frame_width=320):
        self.frame_width = frame_width
        self.face_cascade = cv2.CascadeClassifier(FACE_CASCADE)
        if self.face_cascade.empty():
            raise RuntimeError(f"Cannot load {FACE_CASCADE}")
        self.backend = self._choose(backend)

    # ------------------------------------------------------------------
    def _choose(self, backend):
        if backend in ("auto", "dlib") and os.path.exists(DLIB_MODEL):
            try:
                import dlib
                self.dlib = dlib
                self.dlib_predictor = dlib.shape_predictor(DLIB_MODEL)
                return "dlib"
            except Exception:
                if backend == "dlib":
                    raise
        if backend in ("auto", "lbf") and os.path.exists(LBF_MODEL) and hasattr(cv2, "face"):
            self.facemark = cv2.face.createFacemarkLBF()
            self.facemark.loadModel(LBF_MODEL)
            return "lbf"
        if backend == "lbf":
            raise RuntimeError("OpenCV Facemark LBF not available: run install.sh "
                               "(needs opencv-contrib and models/lbfmodel.yaml)")
        self.eye_cascade = cv2.CascadeClassifier(EYE_CASCADE)
        if self.eye_cascade.empty():
            raise RuntimeError(f"Cannot load {EYE_CASCADE}")
        return "haar"

    # ------------------------------------------------------------------
    def prepare(self, frame):
        """Resize to `frame_width` and convert to an equalised grey image."""
        h, w = frame.shape[:2]
        if w != self.frame_width:
            scale = self.frame_width / float(w)
            frame = cv2.resize(frame, (self.frame_width, int(h * scale)))
        gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return frame, cv2.equalizeHist(gray)

    def find_face(self, gray):
        faces = self.face_cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5,
            minSize=(gray.shape[1] // 6, gray.shape[1] // 6))
        if len(faces) == 0:
            return None
        return tuple(int(v) for v in max(faces, key=lambda f: f[2] * f[3]))  # largest = driver

    def analyse(self, gray):
        result = FrameResult()
        face = self.find_face(gray)
        if face is None:
            return result
        result.face = face
        x, y, w, h = face

        if self.backend == "haar":
            roi = gray[y:y + h // 2 + h // 10, x:x + w]          # upper half of the face
            eyes = self.eye_cascade.detectMultiScale(roi, 1.1, 4, minSize=(w // 8, w // 8))
            result.eye_boxes = [(x + ex, y + ey, ew, eh) for ex, ey, ew, eh in eyes]
            result.eyes_closed = len(eyes) == 0
            return result

        if self.backend == "dlib":
            shape = self.dlib_predictor(gray, self.dlib.rectangle(x, y, x + w, y + h))
            pts = np.array([(p.x, p.y) for p in shape.parts()], dtype=float)
        else:
            ok, landmarks = self.facemark.fit(gray, np.array([face]))
            if not ok:
                return result
            pts = landmarks[0][0]
        result.landmarks = pts
        result.ear = (eye_aspect_ratio(pts[LEFT_EYE]) + eye_aspect_ratio(pts[RIGHT_EYE])) / 2.0
        return result

    # ------------------------------------------------------------------
    @staticmethod
    def draw(frame, result, closed_for, threshold, status):
        """Draw the face box, eye points and text (only used with --show)."""
        colour = (0, 0, 255) if status != "AWAKE" else (0, 200, 0)
        if result.face is not None:
            x, y, w, h = result.face
            cv2.rectangle(frame, (x, y), (x + w, y + h), colour, 1)
        if result.landmarks is not None:
            for p in np.vstack([result.landmarks[RIGHT_EYE], result.landmarks[LEFT_EYE]]):
                cv2.circle(frame, (int(p[0]), int(p[1])), 1, (0, 255, 255), -1)
        for ex, ey, ew, eh in result.eye_boxes:
            cv2.rectangle(frame, (ex, ey), (ex + ew, ey + eh), (255, 255, 0), 1)
        ear = "--" if result.ear is None else f"{result.ear:.2f}"
        cv2.putText(frame, f"EAR {ear} (thr {threshold:.2f})", (5, 15),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
        cv2.putText(frame, f"closed {closed_for:.1f}s  {status}", (5, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, colour, 1)
        return frame
