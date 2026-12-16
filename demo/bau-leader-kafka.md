# Demo bầu lại controller leader Kafka

Bài bổ sung sau bốn bài hiện có. Mục tiêu là quan sát **Kafka tự bầu controller leader mới** và kiểm tra **đơn mới vẫn tới Bếp khi node cũ đang dừng**. Chạy PowerShell ở thư mục `distributed-order-system`, mở [POS01](http://localhost:5174/branch/POS01) và [Bếp](http://localhost:5174/kitchen).

## 1. Xem leader hiện tại

Kiểm tra ba container Kafka đang chạy. Dùng công cụ quorum để đọc `LeaderId` và `LeaderEpoch`. PowerShell xác định node cần dừng từ `LeaderId` thực tế, rồi chọn một node khác để quan sát sau khi dừng. Nếu chưa có đủ ba node hoặc lệnh đọc quorum chưa thành công, hoàn tất kiểm tra trước khi gây lỗi.

```powershell
Set-Location 'D:\he-thong-phan-tan\btl\distributed-order-system'
docker compose --profile full ps kafka1 kafka2 kafka3

function Get-DemoQuorumStatus {
    param([ValidateSet('kafka1', 'kafka2', 'kafka3')][string]$ProbeNode = 'kafka1')
    docker compose --profile full exec -T $ProbeNode /opt/kafka/bin/kafka-metadata-quorum.sh --bootstrap-server "${ProbeNode}:19092" describe --status
    if ($LASTEXITCODE -ne 0) { throw "Không đọc được quorum từ $ProbeNode." }
}

$demoQuorumBefore = Get-DemoQuorumStatus
$demoQuorumBefore
$demoLeaderMatch = [regex]::Match(($demoQuorumBefore -join "`n"), '(?m)^LeaderId:[ \t]*([123])[ \t]*\r?$')
if (-not $demoLeaderMatch.Success) { throw 'Chưa xác định được controller leader.' }
$demoLeader = "kafka$($demoLeaderMatch.Groups[1].Value)"
$demoSurvivor = if ($demoLeader -eq 'kafka1') { 'kafka2' } else { 'kafka1' }
"Controller leader sẽ dừng: $demoLeader"
```

> Dạ, cụm có ba node tham gia quorum. Đây là controller leader hiện tại và đây là epoch trước khi em gây lỗi.

## 2. Dừng leader và quan sát Kafka bầu lại

```powershell
docker compose --profile full stop $demoLeader
docker compose --profile full ps --all kafka1 kafka2 kafka3
Get-DemoQuorumStatus $demoSurvivor
```

Chờ thấy **`LeaderId` khác trước** và **`LeaderEpoch` tăng**. Nếu chưa đọc được quorum trong lúc chuyển vai trò, thử lại lệnh `Get-DemoQuorumStatus $demoSurvivor`. `CurrentVoters` liệt kê voter cấu hình của quorum, nên ID của node đã dừng có thể vẫn xuất hiện. Dùng `docker compose ps --all` để chỉ container cũ đang dừng.

> Dạ, node cũ đang dừng. Hai controller còn lại vẫn đủ đa số và Kafka đã chọn controller leader mới.

## 3. Tạo đơn mới khi node cũ còn dừng

1. Đặt một Trà đá ở POS01 và ghi lại mã đơn.
2. Chờ đơn **Đã giữ**, rồi tìm đúng mã phiếu trong cột **Chờ nấu** ở Bếp.
3. Chỉ lại cửa sổ Docker để thấy node cũ vẫn **Exited**. Đây là bằng chứng luồng đặt món hoạt động sau khi cụm bầu leader mới. Có thể có một khoảng gián đoạn ngắn lúc chuyển vai trò.
4. Bấm **mã đơn** trên dòng đơn để chiếu mốc POS lưu đơn, Kafka xác nhận và bản ghi tại Kho, Bếp. Khi trình diễn riêng Bài 4, mở [Giám sát](http://localhost:5174/monitor) để thấy Kho từ **2/2** xuống **1/2** tiến trình sẵn sàng. Truy vết đơn tạo trong lúc lỗi sẽ hiện tiến trình Kho đã xử lý nó.

> Dạ, em tạo đơn này sau khi Kafka đã bầu lại. Node cũ vẫn dừng, còn đơn vừa tạo đã được giữ nguyên liệu và tới Bếp.

## 4. Khôi phục node

```powershell
docker compose --profile full start $demoLeader
docker compose --profile full ps --all kafka1 kafka2 kafka3
Get-DemoQuorumStatus $demoSurvivor
```

Kiểm tra cả ba container hoạt động. Nếu trong lúc diễn tập đơn mới chưa tới Bếp, ghi lại trạng thái đã quan sát rồi khởi động lại node đã dừng bằng lệnh ở trên.

Controller leader quản lý metadata của cụm. Leader của từng phân vùng phụ trách dữ liệu của phân vùng đó. Bài 4 với hai tiến trình Kho minh họa cơ chế Kafka phân công lại công việc khi mất một consumer.

[Cấu hình Kafka](../docker/kafka.yml) · [Tài liệu công cụ quan sát quorum](https://kafka.apache.org/43/operations/kraft/#metadata-quorum-tool)
