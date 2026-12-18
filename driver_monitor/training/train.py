
import pandas as pd
import joblib

from pathlib import Path
from sklearn.model_selection import train_test_split
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix
)

# Đọc dữ liệu đã làm sạch
df = pd.read_csv("dataset/features_clean.csv")

# Các đặc trưng đầu vào
feature_columns = [
    "left_ear",
    "right_ear",
    "ear",
    "mar",
    "mean_ear"
]

X = df[feature_columns]
y = df["label"]

# Kiểm tra số lớp
print("Cac nhan:", y.unique())
print("\nSo luong mau:")
print(y.value_counts())

if y.nunique() < 2:
    raise ValueError("Can it nhat 2 nhan de huan luyen!")

# Chia dữ liệu: 80% train, 20% test
X_train, X_test, y_train, y_test = train_test_split(
    X,
    y,
    test_size=0.2,
    random_state=42,
    stratify=y
)

print("\nSo mau train:", len(X_train))
print("So mau test:", len(X_test))

# Khởi tạo Random Forest
model = RandomForestClassifier(
    n_estimators=300,
    max_depth=15,
    min_samples_split=5,
    class_weight="balanced",
    random_state=42,
    n_jobs=-1
)

# Huấn luyện
print("\nDang huan luyen mo hinh...")
model.fit(X_train, y_train)

# Dự đoán
y_pred = model.predict(X_test)

# Đánh giá
accuracy = accuracy_score(y_test, y_pred)

print("\n========== KET QUA ==========")
print("Accuracy:", round(accuracy * 100, 2), "%")

print("\nClassification Report:")
print(classification_report(y_test, y_pred, zero_division=0))

print("\nConfusion Matrix:")
print(confusion_matrix(
    y_test,
    y_pred,
    labels=["alert", "drowsy", "yawning"]
))

# Lưu mô hình
Path("models").mkdir(exist_ok=True)

joblib.dump(
    {
        "model": model,
        "features": feature_columns
    },
    "models/driver_rf.pkl"
)

print("\nDa luu mo hinh: models/driver_rf.pkl")
