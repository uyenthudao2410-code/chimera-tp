# Chạy nhiều dự án qua dịch vụ Chimera

Khi daemon trên máy đã bật `lab`, các phiên gửi lệnh thuộc diện điều phối vào cùng daemon sẽ dùng chung hàng đợi. Với mã nguồn, hãy mở một phiên đọc để hỏi nhiều câu về cùng phiên bản. Khi lưu thay đổi, chạy `refresh` để kiểm tra lại trên đĩa. Bộ nhớ này thuộc từng máy và từng phiên.

## Thử trên Windows

Chạy trong PowerShell ở thư mục gốc của kho mã.

```powershell
Set-Location -LiteralPath 'E:\DEV\chimera-tp'
$projects = @(
    'E:\DEV\chimera-tp'
    'E:\DEV\T-ONE'
    'E:\DEV\Chung\novel-hub'
    'E:\DEV\Chung\.ch-relay'
    'E:\DEV\HR STA\HD'
)
python -B -m benchmarks.source_service @projects --interactive
```

Gõ `summary` để đọc kết quả đã lưu của cả năm dự án. Gõ `files 2` để xem danh sách ở dự án thứ hai rồi `only 2 1 3` để xem tệp thứ nhất và thứ ba trong danh sách đó. Nếu cần đọc lại một tệp vừa sửa, dùng `update 2 1`. Các tệp còn lại vẫn là bản cũ. Dùng `refresh` trước khi kết luận về toàn bộ danh sách đã chọn. Nếu phiên hết hạn hoặc daemon vừa khởi động lại, mở kết nối mới và đọc lại bằng `live`. Gõ `quit` để đóng phiên.

Bỏ `--interactive` để chạy lần lượt `live`, `summary` và `refresh` rồi thoát. Dùng thêm `--json` để nhận mỗi kết quả trên một dòng. Theo mặc định, chương trình lấy mẫu tối đa 64 tệp và 1 MiB từ Git cho mỗi dự án. Chỉ số của mẫu chỉ phản ánh các tệp đã chọn. Dùng `--manifest` cho [danh sách tệp cụ thể](SOURCE_FACTS.md).

## Thử trên Linux

Trong thư mục gốc của kho mã, chạy `python3 -B -m benchmarks.source_service .`. Mọi phiên của lệnh này đều kết nối đến `127.0.0.1` của chính máy chạy lệnh qua HTTP MCP. Cổng mặc định là `9780`. Nếu kết nối thất bại, chương trình báo lỗi và thoát. Trình mở [Start-SourceViews.ps1](reports/Start-SourceViews.ps1) trong bộ thử nghiệm v4 chạy độc lập và có bộ nhớ riêng.

## Bật và quay lại bản cũ

Lệnh khởi động dịch vụ vẫn là `python -m chimera_tp daemon`. Trước khi chuyển phiên bản, bộ quản lý bản phát hành phải kiểm tra mục tiêu bằng `ReleaseConductor.verify_standby`. Tệp tùy chọn `daemon-batch.json` nằm trong thư mục vận hành của daemon, mặc định là `~/.chimera_ops`. Tệp là JSON UTF-8, tối đa 2.048 byte và chỉ chứa ba trường.

- `epoch` là tên thư mục bản phát hành đã xác minh trên máy đó.
- `manifest_sha256` là SHA-256 dạng hex chữ thường tính trên **byte gốc** của `RELEASE_MANIFEST.json` ở thư mục đó. Hai máy dùng chung mã Python có thể có hai giá trị khác nhau do các thư viện bản địa và thời điểm tạo.
- `mode` nhận `lab`, `shadow` hoặc `legacy`. [Hướng dẫn bộ điều phối](BATCH_SCHEDULER.md) mô tả tác dụng của từng chế độ.

Nếu môi trường của tiến trình đã đặt `CHIMERA_BATCH_MODE`, giá trị đó được ưu tiên. Tệp thiếu, sai định dạng hoặc thuộc bản phát hành khác sẽ bị bỏ qua. Chính sách chỉ được đọc khi daemon khởi động. Khi chuyển sang phiên bản mới cần xác minh lại và chọn chế độ cho đúng bản đó. Không chép tệp chính sách giữa hai máy.

Muốn giữ nguyên mã và tắt chế độ thử, đặt `mode` thành `legacy` rồi khởi động lại dịch vụ trong lúc không có việc đang chạy. Để phục hồi cả mã, xác minh `rollback_epoch` trong `DESIRED_RELEASE.json` rồi dùng `ReleaseConductor.write_desired_manifest` để chọn bản đó. Trên Linux, kiểm tra `chimera-release-watcher.path` đang hoạt động trước khi ghi. Trên Windows, chạy `python -B scripts/chimera_release_watcher.py --converge --releases-root "$env:LOCALAPPDATA\chimera\releases"` từ PowerShell độc lập với daemon. Đối chiếu `RELEASE_RECEIPT.json`, thư mục chạy và beacon `http://127.0.0.1:9780/.well-known/chimera.json` sau khi chuyển.

Bộ điều phối vẫn tôn trọng giới hạn nhận việc của từng máy. Việc cập nhật dịch vụ không thay đổi dự trữ ổ đĩa, ưu tiên CPU hay khả năng nhận việc của máy kia. Xem [kết quả đo tốc độ theo loại truy vấn](reports/source_20261221.md) trước khi so sánh hiệu năng.
