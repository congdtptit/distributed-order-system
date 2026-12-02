# Kịch bản trình bày demo hệ thống đặt món phân tán

Hướng dẫn thao tác và lệnh PowerShell cho cụm `d:\distributed-order-system-1`, đối chiếu 1–1 với 4 cơ chế phân tán trọng tâm (Mục III, Phần III) và các ca kiểm thử phân tán (`KT-08`, `KT-07`, `KT-06`, `KT-10`) trong báo cáo (`report/`).

## Tab trình duyệt mở sẵn

- **Chi nhánh `POS01`**: `http://localhost:5174/branch/POS01` *(chuyển nhanh `POS01` / `POS02` / `ONLINE` ở góc trên bên phải)*
- **Bếp trung tâm**: `http://localhost:5174/kitchen`
- **Quản lý (báo cáo trung tâm)**: `http://localhost:5174/reports`
- *(Tùy chọn)* **Kho**: `http://localhost:5174/inventory` · **Giám sát**: `http://localhost:5174/monitor` · **Kafka UI**: `http://localhost:8080`

---

## 0. Reset sạch dữ liệu (chạy trước giờ demo)

Bật chế độ demo (`MENU_STALE_MINUTES=1`, `INVENTORY_HEARTBEAT_S=20`), xóa volume cũ, dựng đủ 21 container rồi nạp dữ liệu mẫu qua [demo_data.py](../backend/scripts/demo_data.py):

```powershell
cd D:\distributed-order-system-1
$env:MENU_STALE_MINUTES = "1"
$env:INVENTORY_HEARTBEAT_S = "20"
docker compose --profile full down -v --remove-orphans
docker compose --profile full up -d --wait --wait-timeout 600
docker compose exec -T tools python scripts/demo_data.py
```

*(Nếu cụm đã chạy sẵn và không cần xóa dữ liệu cũ, chỉ cần đảm bảo container `tools` đang bật bằng `docker compose up -d tools` nếu muốn chạy script.)*

### Kiểm tra nhanh trước khi chiếu

```powershell
8101,8102,8201,8301,8302,8303,8401 | ForEach-Object {
  "$($_): " + (Invoke-RestMethod "http://localhost:$_/health" | ConvertTo-Json -Compress)
}
(Invoke-RestMethod "http://localhost:8401/reports/summary").branches | Select-Object branch_id, total, data_age_s
docker compose exec tools python scripts/check_invariants.py
```

---

## 1. Mất mạng truyền tin tại `POS01` (`KT-08` — Cơ chế 3.1 Hàng chờ gửi)

**Chứng minh:** Điểm bán vẫn nhận đơn khi mất mạng, hủy dứt điểm được đơn chưa gửi đi, và tự đẩy tiếp đơn còn lại khi có mạng mà không mất thứ tự.

1. Ngắt mạng Kafka của `pos01` *(giữ nguyên DB và HTTP API)*:
   ```powershell
   docker network disconnect order-system_kafka-net order-system-pos01-1
   ```
2. Trên tab `POS01` *(~5 giây sau góc trên hiện đỏ `Mất kết nối Kafka`)*:
   - Tạo **đơn 1** → bấm **Hủy đơn** → **Xác nhận hủy** → đơn chuyển `Đã hủy` ngay tại chỗ *(không qua Kho/Bếp)*.
   - Tạo **đơn 2** → giữ nguyên *(cột `Gửi đi` báo `Chưa gửi, bếp chưa nhận`)*.
3. Nối mạng lại *(bắt buộc kèm `--alias pos01`)*:
   ```powershell
   docker network connect --alias pos01 order-system_kafka-net order-system-pos01-1
   ```
4. **Kết quả:** Đơn 1 không bao giờ xuất hiện ở Bếp; đơn 2 tự gửi qua Kafka lên `Đã giữ` và hiện phiếu ở `Chờ nấu`.

---

## 2. Tắt Kho: Hủy tới Bếp trước đơn (`KT-07` — Cơ chế 3.2 & 3.3)

**Chứng minh:** Giao tiếp bất đồng bộ cho phép yêu cầu hủy đến Bếp trước thông điệp giữ kho; Kho khi sống lại vẫn giữ rồi hoàn đúng 1 lần.

1. Tắt cả 2 thực thể Kho:
   ```powershell
   docker compose --profile full stop inventory-1 inventory-2
   ```
2. Trên tab `POS01`: tạo 1 `Phở bò` → chờ cột `Gửi đi` báo `Đã gửi đi` *(trạng thái dừng ở `Chờ Kho`)* → bấm **Hủy đơn** → **Xác nhận hủy** → trạng thái gắn nhãn `Bếp sẽ không nấu`.
3. Bật lại Kho:
   ```powershell
   docker compose --profile full start inventory-1 inventory-2
   ```
4. **Kết quả:** Sau vài giây, Kho giữ xong chuyển Bếp; Bếp gặp trạng thái chờ hủy nên tự chốt `Đã hủy` (không mở phiếu nấu) và hoàn kho đúng 1 lần; đơn trên `POS01` lên `Đã hủy`.

---

## 3. Tranh chấp `Hủy đơn` và `Bắt đầu nấu` (`KT-06` — Cơ chế 3.3 Phân xử tại Bếp)

**Chứng minh:** Bếp là điểm phân xử duy nhất khi đơn đã rời điểm bán; không bao giờ xảy ra tình trạng chi nhánh báo hủy trong khi Bếp vẫn nấu. *(Chỉ thao tác UI, không cần lệnh.)*

1. Tạo 1 `Phở bò` ở `POS01`, chờ lên `Đã giữ` và phiếu hiện ở cột `Chờ nấu` bên tab Bếp.
2. Mở sẵn hộp thoại **Hủy đơn** bên `POS01` (chọn lý do), rồi bấm **Xác nhận hủy** (`POS01`) và **Bắt đầu nấu** (`Bếp`) gần như cùng lúc:
   - Nếu Bếp ghi nhận trước: `POS01` hiện `Không hủy được: bếp đã bắt đầu nấu`, đơn giữ nguyên `Đã giữ`; `POS01`, Kho và Bếp thống nhất cùng một kết quả.
   - *(Muốn thử chiều ngược lại: tạo đơn mới, bấm **Xác nhận hủy** trước ~0,5 giây rồi mới bấm **Bắt đầu nấu** → Bếp báo `Phiếu vừa đổi trạng thái, đã tải lại`, đơn chuyển `Đã hủy`.)*

---

## 4. Ngắt nhân bản về trung tâm (`KT-10` — Cơ chế 3.4 Nhân bản & Báo cáo)

**Chứng minh:** Báo cáo trung tâm đọc từ PostgreSQL logical replication nên không ảnh hưởng luồng bán hàng, chỉ rõ độ mới từng nguồn, và tự đồng bộ lại khi nối mạng.

1. Ngắt đường nhân bản của `pos01-db` khỏi `central-db`:
   ```powershell
   docker network disconnect order-system_replication-net order-system-pos01-db-1
   ```
2. Tạo 1 đơn mới ở `POS01` *(có thể tạo thêm 1 đơn ở `POS02` để đối chiếu)*. Mở tab **Quản lý** (`/reports`):
   - Báo cáo vẫn phản hồi bình thường;
   - Mốc `Dữ liệu tính đến` của `POS01` đứng yên *(sau 30 giây chuyển chấm vàng)* và chưa cộng đơn mới, trong khi `POS02` và `ONLINE` vẫn cập nhật.
3. Nối lại nhân bản *(bắt buộc kèm `--alias pos01-db`)*:
   ```powershell
   docker network connect --alias pos01-db order-system_replication-net order-system-pos01-db-1
   ```
4. **Kết quả:** Sau vài giây, mốc của `POS01` cập nhật lại và tổng số đơn khớp với chi nhánh.

---

## Dự phòng nhanh nếu thầy hỏi thêm

- **Chịu lỗi cụm 3 broker Kafka (`KT-09`):** Dừng 1 broker rồi tạo đơn vẫn chạy bình thường:
  ```powershell
  docker compose --profile full stop kafka2
  # ... tạo đơn ở POS01 ...
  docker compose --profile full start kafka2
  ```
- **Xem trạng thái container và các mạng đang gắn:**
  ```powershell
  docker compose --profile full ps --format "table {{.Service}}\t{{.State}}\t{{.Status}}"
  docker inspect -f "{{.Name}}: {{range `$k, `$v := .NetworkSettings.Networks}}{{`$k}} {{end}}" order-system-pos01-1 order-system-pos01-db-1
  ```
