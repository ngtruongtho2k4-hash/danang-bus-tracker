
import pandas as pd
from pathlib import Path

# Duong dan
input_file = Path("dataset/features.csv")
output_file = Path("dataset/features_clean.csv")

# Kiem tra file
if not input_file.exists():
    raise FileNotFoundError("Khong tim thay features.csv")

# Ten 6 cot cua du lieu goc
columns = [
    "left_ear",
    "right_ear",
    "EAR",
    "MAR",
    "label",
    "timestamp"
]

# Doc CSV khong co header
df = pd.read_csv(input_file, header=None)

# Kiem tra so cot
if df.shape[1] != 6:
    raise ValueError(
        f"Du lieu can 6 cot, hien tai co {df.shape[1]} cot"
    )

# Gan ten cot
df.columns = columns

# Chuan hoa ten cot
df.columns = df.columns.str.strip().str.lower()

# Chuan hoa nhan
df["label"] = (
    df["label"]
    .astype(str)
    .str.strip()
    .str.lower()
    .str.replace(" ", "_")
)

# Chuyen doi nhan
label_map = {
    "alert": "alert",
    "closed_eyes": "drowsy",
    "drowsy": "drowsy",
    "yawning": "yawning",
    "yawn": "yawning"
}

df["label"] = df["label"].map(label_map)

# Chuyen cac cot dac trung sang so
features = ["left_ear", "right_ear", "ear", "mar"]

for col in features:
    df[col] = pd.to_numeric(df[col], errors="coerce")

# Loai bo dong du lieu loi
df = df.dropna(subset=features + ["label"])

# Tao dac trung EAR trung binh
df["mean_ear"] = (
    df["left_ear"] + df["right_ear"]
) / 2

# Tao thu muc neu chua co
output_file.parent.mkdir(parents=True, exist_ok=True)

# Luu file moi
df.to_csv(output_file, index=False)

# Hien thi ket qua
print("\n========== XU LY DU LIEU THANH CONG ==========")

print("\nCac cot:")
print(df.columns.tolist())

print("\nTong so mau:", len(df))

print("\nSo luong tung nhan:")
print(df["label"].value_counts())

print("\n5 dong dau:")
print(df.head())

print("\nDa luu file:", output_file)
