
import cv2
import mediapipe as mp
import numpy as np
import pandas as pd
import os
import time
from datetime import datetime
from pathlib import Path

# ==========================================
# 1. DUONG DAN DU AN
# ==========================================

# Trong repo danang-bus-tracker script nằm cùng thư mục với dataset/ (project gốc: src/ -> parents[1])
ROOT_DIR = Path(__file__).resolve().parent

DATASET_DIR = ROOT_DIR / "dataset"
CSV_PATH = DATASET_DIR / "features.csv"

os.makedirs(DATASET_DIR, exist_ok=True)

# ==========================================
# 2. CAC NHAN DU LIEU
# ==========================================

CLASSES = {
    "1": "alert",
    "2": "closed_eyes",
    "3": "yawning"
}

current_label = None
saved_count = 0

# ==========================================
# 3. KHOI TAO MEDIAPIPE
# ==========================================

mp_face_mesh = mp.solutions.face_mesh

face_mesh = mp_face_mesh.FaceMesh(
    max_num_faces=1,
    refine_landmarks=True,
    min_detection_confidence=0.5,
    min_tracking_confidence=0.5
)

# ==========================================
# 4. CAC DIEM LANDMARK
# ==========================================

LEFT_EYE = [362, 385, 387, 263, 373, 380]

RIGHT_EYE = [33, 160, 158, 133, 153, 144]

# ==========================================
# 5. HAM TINH KHOANG CACH
# ==========================================

def distance(p1, p2):
    return np.linalg.norm(
        np.array(p1) - np.array(p2)
    )

# ==========================================
# 6. HAM TINH EAR
# ==========================================

def calculate_ear(landmarks, eye):

    p = [
        (landmarks[i].x, landmarks[i].y)
        for i in eye
    ]

    vertical_1 = distance(p[1], p[5])
    vertical_2 = distance(p[2], p[4])

    horizontal = distance(p[0], p[3])

    ear = (
        vertical_1 + vertical_2
    ) / (2 * horizontal + 1e-6)

    return ear

# ==========================================
# 7. HAM TINH MAR
# ==========================================

def calculate_mar(landmarks):

    # Diem giua tren va duoi cua mieng
    top = landmarks[13]
    bottom = landmarks[14]

    # Diem trai va phai cua mieng
    left = landmarks[78]
    right = landmarks[308]

    vertical = distance(
        (top.x, top.y),
        (bottom.x, bottom.y)
    )

    horizontal = distance(
        (left.x, left.y),
        (right.x, right.y)
    )

    return vertical / (horizontal + 1e-6)

# ==========================================
# 8. KHOI TAO FILE CSV
# ==========================================

columns = [
    "left_ear",
    "right_ear",
    "EAR",
    "MAR",
    "label",
    "timestamp"
]

if not CSV_PATH.exists():

    pd.DataFrame(
        columns=columns
    ).to_csv(CSV_PATH, index=False)

# ==========================================
# 9. MO WEBCAM
# ==========================================

camera = cv2.VideoCapture(0, cv2.CAP_DSHOW)

if not camera.isOpened():

    print("LOI: KHONG MO DUOC WEBCAM")

    face_mesh.close()
    raise SystemExit

camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)

print("--------------------------------")
print(" DRIVER MONITORING AI")
print("--------------------------------")
print("1: TINH TAO")
print("2: NHAM MAT")
print("3: NGAP")
print("S: LUU MAU DU LIEU")
print("Q: THOAT")
print("--------------------------------")

# ==========================================
# 10. VONG LAP DOC WEBCAM
# ==========================================

try:

    while True:

        ret, frame = camera.read()

        if not ret:

            print("Khong doc duoc hinh anh")
            break

        frame = cv2.flip(frame, 1)

        rgb = cv2.cvtColor(
            frame,
            cv2.COLOR_BGR2RGB
        )

        results = face_mesh.process(rgb)

        face_detected = False

        left_ear = 0.0
        right_ear = 0.0
        ear = 0.0
        mar = 0.0

        # ----------------------------------
        # PHAT HIEN KHUON MAT
        # ----------------------------------

        if results.multi_face_landmarks:

            face_detected = True

            landmarks = (
                results.multi_face_landmarks[0].landmark
            )

            # Tinh EAR
            left_ear = calculate_ear(
                landmarks,
                LEFT_EYE
            )

            right_ear = calculate_ear(
                landmarks,
                RIGHT_EYE
            )

            ear = (left_ear + right_ear) / 2

            # Tinh MAR
            mar = calculate_mar(landmarks)

            # Ve landmark len khuon mat
            h, w, _ = frame.shape

            for point in landmarks:

                x = int(point.x * w)
                y = int(point.y * h)

                cv2.circle(
                    frame,
                    (x, y),
                    1,
                    (0, 255, 0),
                    -1
                )

        # ----------------------------------
        # HIEN THI THONG SO
        # ----------------------------------

        cv2.putText(
            frame,
            f"EAR: {ear:.3f}",
            (20, 40),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 255, 0),
            2
        )

        cv2.putText(
            frame,
            f"MAR: {mar:.3f}",
            (20, 75),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 255, 0),
            2
        )

        label_text = current_label or "NOT SELECTED"

        cv2.putText(
            frame,
            f"LABEL: {label_text}",
            (20, 110),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 255, 255),
            2
        )

        cv2.putText(
            frame,
            f"SAVED: {saved_count}",
            (20, 145),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 255, 0),
            2
        )

        if not face_detected:

            cv2.putText(
                frame,
                "NO FACE DETECTED",
                (20, 190),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (0, 0, 255),
                2
            )

        # ----------------------------------
        # HIEN THI HUONG DAN
        # ----------------------------------

        cv2.putText(
            frame,
            "1: ALERT | 2: CLOSED EYES | 3: YAWNING",
            (20, frame.shape[0] - 50),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 0),
            2
        )

        cv2.putText(
            frame,
            "S: SAVE DATA | Q: QUIT",
            (20, frame.shape[0] - 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 0),
            2
        )

        cv2.imshow(
            "DRIVER MONITORING - DATA COLLECTION",
            frame
        )

        # ----------------------------------
        # XU LY BAN PHIM
        # ----------------------------------

        key = cv2.waitKey(1) & 0xFF

        if key == ord("1"):

            current_label = "alert"
            print("Da chon: ALERT")

        elif key == ord("2"):

            current_label = "closed_eyes"
            print("Da chon: CLOSED EYES")

        elif key == ord("3"):

            current_label = "yawning"
            print("Da chon: YAWNING")

        elif key == ord("s"):

            if not face_detected:

                print("Khong co khuon mat!")

            elif current_label is None:

                print("Hay chon nhan truoc!")

            else:

                new_data = pd.DataFrame(
                    [[
                        left_ear,
                        right_ear,
                        ear,
                        mar,
                        current_label,
                        datetime.now().isoformat(
                            timespec="seconds"
                        )
                    ]],
                    columns=columns
                )

                new_data.to_csv(
                    CSV_PATH,
                    mode="a",
                    header=False,
                    index=False
                )

                saved_count += 1

                print(
                    f"Da luu {saved_count}: "
                    f"{current_label} | "
                    f"EAR={ear:.3f} | "
                    f"MAR={mar:.3f}"
                )

        elif key == ord("q"):

            break

finally:

    camera.release()
    face_mesh.close()
    cv2.destroyAllWindows()

    print("Da dong webcam.")
    print("Du lieu duoc luu tai:", CSV_PATH)
