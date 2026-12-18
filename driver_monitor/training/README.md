# Thu dữ liệu và train lại model (project DriverMonitoringAI)

Các script dưới đây được giữ nguyên từ project gốc:

| File | Việc |
|---|---|
| `collect_data.py` | Mở webcam 1280×720. Bấm `1` (tỉnh táo) / `2` (nhắm mắt) / `3` (ngáp) để chọn nhãn, bấm `S` để lưu một mẫu vào `dataset/features.csv` |
| `prepare_data.py` | Làm sạch dữ liệu, đổi nhãn `closed_eyes` thành `drowsy`, thêm cột `mean_ear`, ghi ra `dataset/features_clean.csv` |
| `train.py` | Train Random Forest 300 cây (80/20) và lưu `models/driver_rf.pkl` |

Dataset hiện có 1.200 mẫu (mỗi nhãn 400), của **1 người**.

Chạy cả ba lệnh **trong thư mục `training`**. Dữ liệu nằm ở `training/dataset/`, model mới được lưu ở `training/models/`.

```powershell
cd driver_monitor\training
python collect_data.py
python prepare_data.py
python train.py
copy models\driver_rf.pkl ..\ai_model\driver_rf.pkl
```

Bước cuối chép model mới vào `ai_model/` để `driver_monitor.py` dùng.

## Để model chính xác hơn
1. **Thu dữ liệu của nhiều người**, ít nhất 5–10 tài xế. Thu ở nhiều điều kiện ánh sáng, có và không đeo kính.
2. **Thêm nhãn "nói chuyện / cười"** vào nhóm `alert`. Hiện model hay nhầm miệng hé là ngáp.
3. **Giữ camera đúng 1280×720** khi thu dữ liệu. `driver_monitor.py` mặc định coi dữ liệu train ở tỉ lệ 16:9. Nếu thu ở tỉ lệ khác, chạy với `--train-aspect` tương ứng (vd `--train-aspect 4:3`).
4. Khi chia train/test, **tách theo người** (người dùng để test không có trong tập train), để biết model có dùng được cho tài xế mới không.
