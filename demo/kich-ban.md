# Kịch bản trình bày demo hệ thống đặt món phân tán

Trình bày theo thứ tự **KT-08 → KT-07 → KT-10 → Bài 4 Telegram**. Ở mỗi bài, chỉ cùng một mã đơn từ lúc tạo đến khi thấy kết quả. Bài 4 có hai đơn cần phân biệt. Đơn A chứng minh việc đặt món vẫn đi qua Kho trong thời gian xảy ra lỗi. Đơn B xác minh luồng đặt món sau khi tiến trình Kho quay lại Kafka.

## Tab trình duyệt mở sẵn

- [POS01](http://localhost:5174/branch/POS01) và [POS02](http://localhost:5174/branch/POS02) để tạo đơn.
- [Bếp](http://localhost:5174/kitchen) để đối chiếu phiếu **Chờ nấu**.
- [Quản lý](http://localhost:5174/reports) để xem mốc nhân bản từng nguồn.
- [Kho](http://localhost:5174/inventory), [Giám sát](http://localhost:5174/monitor) và [Kafka UI](http://localhost:8080) khi cần đối chiếu thêm. Mở sẵn nhóm Telegram đã thêm bot demo.

---

## 0. Chuẩn bị trước khi demo

Mở hai cửa sổ PowerShell. Dùng cửa sổ **Docker** để chạy lệnh tạo sự cố và kiểm tra container. Dùng cửa sổ **Telegram** để chạy bộ giám sát khi đến bài 4. Trong cửa sổ Docker, kiểm tra cụm hiện tại.

```powershell
Set-Location 'D:\he-thong-phan-tan\btl\distributed-order-system'
docker compose --profile full ps --all frontend pos01 pos02 kitchen inventory-1 inventory-2 query tools
```

Nếu cụm đang tắt, chạy `docker compose --profile full up -d --wait --wait-timeout 180`. Kiểm tra **Trà đá** và **Phở bò** còn đặt được tại POS01. Ghi lại vài ký tự đầu của mã đơn và để màn hình POS01 cạnh Bếp.

Nếu đang diễn tập tiếp từ một cảnh báo cũ và `inventory-1` còn dừng, chạy watcher bản mới ở cửa sổ Telegram. Nếu nút **Khôi phục ngay** báo đã dùng một lần, chạy lệnh dưới trong cửa sổ Docker. Đợi thông báo đã tham gia lại Kafka, tạo một đơn mới tại POS01, để phiếu ở **Chờ nấu** và đợi tin **Đã phục hồi**. Dùng `Ctrl+C` ở cửa sổ Telegram trước khi quay về bài 1.

```powershell
docker compose --profile full start inventory-1
```

### Kiểm tra nhanh trước khi chiếu

```powershell
8101,8102,8201,8301,8302,8303,8401 | ForEach-Object {
  "$($_): " + (Invoke-RestMethod "http://localhost:$_/health" | ConvertTo-Json -Compress)
}
(Invoke-RestMethod "http://localhost:8401/reports/summary").branches | Select-Object branch_id, total, data_age_s
docker compose exec -T tools python scripts/check_invariants.py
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

> Dạ, khi mất đường Kafka, quầy vẫn ghi được đơn vào cơ sở dữ liệu cục bộ. Đơn chưa từng thử gửi có thể hủy tại quầy. Đơn còn lại được gửi tiếp khi kết nối trở lại.

---

## 2. Tắt Kho: Hủy tới Bếp trước đơn (`KT-07` — Cơ chế 3.2 & 3.3)

**Chứng minh:** Giao tiếp bất đồng bộ cho phép yêu cầu hủy đến Bếp trước thông điệp giữ kho; Kho khi sống lại vẫn giữ rồi hoàn đúng 1 lần.

Để bộ giám sát Telegram dừng trong bài này. Hai tiến trình Kho cần giữ nguyên trạng thái dừng cho tới khi POS hiện **Bếp sẽ không nấu**.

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

> Dạ, lúc cả hai tiến trình Kho dừng, đơn mới vẫn chờ giữ nguyên liệu. Yêu cầu hủy đi theo đường riêng tới Bếp. Khi Kho chạy lại, hệ thống tiếp tục xử lý và chốt hủy cho đúng đơn.

---

## 3. Ngắt nhân bản về trung tâm (`KT-10` — Cơ chế 3.4 Nhân bản & Báo cáo)

**Chứng minh:** Báo cáo trung tâm đọc từ PostgreSQL logical replication nên không ảnh hưởng luồng bán hàng, chỉ rõ độ mới từng nguồn, và tự đồng bộ lại khi nối mạng.

1. Mở Quản lý, ghi lại tổng số đơn và mốc **Dữ liệu tính đến** của POS01 và POS02. Sau đó ngắt đường nhân bản của `pos01-db` khỏi `central-db`:
   ```powershell
   docker network disconnect order-system_replication-net order-system-pos01-db-1
   ```
2. Tạo một đơn mới ở POS01 và một đơn ở POS02. Trở lại tab **Quản lý**:
   - Báo cáo vẫn phản hồi bình thường;
   - Mốc `Dữ liệu tính đến` của `POS01` đứng yên *(sau 30 giây chuyển chấm vàng)* và chưa cộng đơn mới, trong khi `POS02` và `ONLINE` vẫn cập nhật.
3. Nối lại nhân bản *(bắt buộc kèm `--alias pos01-db`)*:
   ```powershell
   docker network connect --alias pos01-db order-system_replication-net order-system-pos01-db-1
   ```
4. **Kết quả:** Sau vài giây, mốc của `POS01` cập nhật lại và tổng số đơn khớp với chi nhánh.

> Dạ, báo cáo vẫn đọc được dữ liệu đã đồng bộ. Nhìn mốc của từng nguồn, quản lý biết POS01 đang trễ trong khi POS02 vẫn cập nhật. Khi nối lại đường nhân bản, đơn mới của POS01 xuất hiện trong tổng số.

---

## 4. Một tiến trình Kho dừng, đơn mới vẫn tới Bếp

Điểm cần chứng minh là đơn được **tạo, giữ nguyên liệu và đưa tới Bếp trong lúc tiến trình lỗi vẫn đang dừng**. Hai tiến trình Inventory dùng chung nhóm Kafka và DB Kho. Trong bài này, DB Kho và cụm Kafka vẫn hoạt động.

### Chuẩn bị Telegram cho bài 4

Nếu cửa sổ **Telegram** đã có cấu hình bot, dùng lại cửa sổ đó. Nhấn `Ctrl+C` nếu watcher cũ còn chạy, rồi chạy `py ops/inventory_watch.py --auto-after 0`. Nếu thiết lập lần đầu, tạo bot trong [BotFather](https://t.me/BotFather), thêm bot vào nhóm demo và gửi `/start@ten_bot` trong nhóm, thay bằng username thật. Chạy đoạn dưới trong cửa sổ Telegram. Dùng số `chat_id` của nhóm và `user_id` của người thao tác lấy từ kết quả lệnh `--telegram-ids`.

```powershell
Set-Location 'D:\he-thong-phan-tan\btl\distributed-order-system'
$env:TELEGRAM_BOT_TOKEN = [Net.NetworkCredential]::new('', (Read-Host 'Telegram bot token' -AsSecureString)).Password
py ops/inventory_watch.py --telegram-ids
$env:TELEGRAM_CHAT_ID = Read-Host 'Chat ID của nhóm Telegram'
$env:TELEGRAM_ADMIN_IDS = Read-Host 'User ID quản trị viên, cách nhau bằng dấu phẩy'
py ops/inventory_watch.py --auto-after 0
```

Buổi trình diễn chính dùng `--auto-after 0` để bạn có đủ thời gian chứng minh đơn A đã tới Bếp trước khi khôi phục. Giữ cửa sổ Telegram mở cùng container `tools` để watcher kiểm tra thành viên nhóm Kafka.

Dùng bot riêng cho bộ giám sát để quá trình polling không tranh cập nhật với chương trình khác. Bộ giám sát chỉ nhận thao tác từ các User ID đã cấu hình trong đúng nhóm Telegram. Tệp `.inventory-watch.json` giữ xác nhận và lần thử khôi phục của các sự cố đang mở khi chạy lại bộ giám sát.

Cảnh báo kèm trạng thái Docker, số lần restart, cờ hết bộ nhớ (OOM), CPU và RAM của hai tiến trình Kho, tình trạng PostgreSQL qua API tồn kho, Kafka lag của nhóm Inventory và các nhóm lỗi rút từ log. Nút **Chẩn đoán** lấy một bản cập nhật cho sự cố đang mở. Có thể xem cùng báo cáo tại máy bằng `py ops/inventory_watch.py --diagnostics inventory-1` mà không cần token.

Để có mẫu trước sự cố, chạy bộ giám sát khoảng 30 giây khi cả hai tiến trình còn hoạt động rồi mới dừng một tiến trình. CPU/RAM của container đang dừng dùng mẫu cuối cùng có ghi tuổi mẫu. Độ trễ p95 và tỷ lệ probe lỗi tính từ các lần gọi `/stock` trong 5 phút, với p95 tính trên probe thành công. Tỷ lệ HTTP 5xx tính riêng từ tối đa 1.500 dòng log 5 phút gần nhất của tiến trình lỗi, bỏ `/health` và `/monitor`. Bot chỉ gửi tên nhóm lỗi và số lần xuất hiện.

### Trình diễn và lời thoại

1. **Lấy số liệu khi hệ thống còn khỏe.** Kiểm tra hai tiến trình Kho đều đang chạy và để watcher lấy mẫu khoảng 30 giây. Mở POS01, Bếp và nhóm Telegram. Nói với thầy: “Dạ, em sẽ dừng một tiến trình Kho và đặt đơn mới ngay trong lúc tiến trình đó đang dừng.”
2. **Gây lỗi.** Chạy trong cửa sổ Docker và chỉ `inventory-1` ở trạng thái **Exited**, còn `inventory-2` đang **healthy**.

   ```powershell
   docker compose --profile full stop inventory-1
   docker compose --profile full ps --all inventory-1 inventory-2
   ```

3. **Tạo đơn A trong sự cố.** Đặt một **Trà đá** ở POS01 và ghi lại mã đơn. Đợi **Đã giữ**, rồi chỉ đúng phiếu **Chờ nấu** ở Bếp. Chạy lại lệnh `ps --all` ở bước 2 trong lúc thầy nhìn mã đơn. Nói: “Dạ, tiến trình Kho thứ nhất vẫn dừng. Tiến trình còn lại đã giữ nguyên liệu và đẩy đúng phiếu này sang Bếp.”
4. **Đọc cảnh báo Telegram.** Chỉ mã sự cố, dòng CPU/RAM của từng tiến trình, kết quả PostgreSQL và Kafka lag. Nêu tuổi mẫu CPU/RAM nếu đang đọc mẫu cuối của tiến trình đã dừng. Bấm **Chẩn đoán** nếu cần làm mới. Bấm **Đã nhận** để ghi người tiếp nhận, rồi bấm **Khôi phục ngay**. Đợi bot báo tiến trình đã tham gia lại Kafka.
5. **Tạo đơn B sau khi Kafka xác nhận.** Đặt thêm một **Trà đá** tại POS01. Ghi mã khác đơn A và giữ phiếu ở **Chờ nấu**. Bot đối chiếu trạng thái **Đã giữ** ở POS và phiếu Bếp, rồi gửi **Đã phục hồi** kèm mã đơn B. Nói: “Dạ, bot xác nhận sau khi có cả thành viên Kafka quay lại và một đơn mới đi qua Kho tới Bếp.”
6. **Kiểm tra cuối bài.** Hai tiến trình Kho đều trở lại trạng thái hoạt động. Nếu cần chứng minh số liệu tồn kho, chạy `docker compose exec -T tools python scripts/check_invariants.py`.

Hoàn thành bước 5 trước khi gây lỗi lần tiếp theo. Nếu tiến trình đã tham gia lại Kafka rồi dừng trong lúc chờ đơn kiểm tra, bot mở sự cố mới có mã riêng và ghi mã sự cố trước. Lần kiểm tra Kafka bị gián đoạn giữ nguyên trạng thái chờ xác minh đơn đã ghi nhận.

| Mốc | Bằng chứng cần ghi |
|---|---|
| Trong sự cố | `inventory-1` vẫn dừng, đơn mới đã giữ nguyên liệu và có phiếu ở Bếp. |
| Quản trị xác nhận | Cảnh báo và thao tác **Đã nhận** gắn cùng mã sự cố. |
| Sau khôi phục | Tiến trình quay lại nhóm Kafka, đơn kiểm tra tới Bếp và bot báo đúng kết quả. |

### Khi kết quả trên màn hình chưa như dự kiến

| Dấu hiệu | Thao tác tiếp theo |
|---|---|
| Chưa thấy cảnh báo Telegram | Kiểm tra cửa sổ watcher còn chạy và lệnh `ps --all` cho thấy `inventory-1` đã dừng. Watcher cần hai lần kiểm tra lỗi liên tiếp. |
| Telegram báo nút đã dùng một lần | Kiểm tra mã sự cố của nút đang bấm. Nếu là lần diễn tập cũ và container còn dừng, dùng `docker compose --profile full start inventory-1`, rồi hoàn tất đơn B. |
| Đơn A còn **Chờ Kho** | Giữ nguyên container đã dừng, kiểm tra `inventory-2` đang khỏe và chờ Kafka gán lại phân vùng. Chỉ kết luận khi đã thấy đúng mã đơn được giữ và có phiếu ở Bếp trong lúc `inventory-1` vẫn dừng. |
| Đã có tin tham gia lại Kafka nhưng chưa có tin **Đã phục hồi** | Tạo đơn mới sau thời điểm tin Kafka. Giữ phiếu ở **Chờ nấu** để bot đối chiếu được trạng thái của đơn. |
| Muốn trình diễn tự khôi phục | Sau khi đóng sự cố trước, chạy lại watcher với `--auto-after 90`. Lặp bước gây lỗi, tạo đơn A trong lúc lỗi và chờ watcher tự gửi yêu cầu khôi phục. Tiếp tục tạo đơn B khi có tin Kafka. |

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
