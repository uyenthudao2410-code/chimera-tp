# Chimera v44 · Làm mới X-Ray và chỉ mục mã nguồn

Ngày 14/12/2026, cả hai máy đã nhận `infra_xray_refresh_20261214_v44`. Phiên bản gói Python vẫn là `18.0.0`. Mốc so sánh là `infra_exoskeleton_20261213_v43`, nhánh `codex/workstation-integration-20261127` ở `613756eb9eac`. Có sáu mô-đun Python thay đổi hành vi trong bản phát hành này.

## Sai lệch đã tái hiện

Trong kho từ 150 tệp mã nguồn, X-Ray có thể tiếp tục đọc ảnh chụp cũ trong 12 giây. Khi tệp thay đổi, bộ phân tích từng gắn nội dung cũ vào khóa bộ nhớ đệm được tính từ thông tin mới của tệp. Vì thế ngay cả khi tạo lại ảnh chụp, truy vấn vẫn có thể trả sai. Các lớp lưu kết quả MCP bên ngoài cũng bỏ sót thay đổi bên trong thư mục con khi Git chưa thay đổi.

Bản mới so sánh đường dẫn, kích thước, mtime và ctime trước khi dùng lại dữ liệu. Mỗi lần sửa chỉ đọc lại nội dung tệp thay đổi, trừ lúc phải gom lại các khối lưu tạm hoặc ảnh chụp hết hạn. Những người đọc trước đó giữ nguyên phiên bản đang đọc. Sáu yêu cầu đồng thời cho cùng một phiên bản giờ chỉ gọi bộ phân tích một lần. Mỗi ảnh chụp giữ tối đa tám tập khối tạm. Khóa tra cứu nhanh dựa vào thông tin hệ thống tệp. Nếu ghi lại nội dung mà giữ nguyên toàn bộ dấu hiệu này, cơ chế phát hiện nhanh có thể bỏ sót thay đổi.

Chỉ mục SQLite trước đây có thể lấy nhầm văn bản khi đổi thư mục gốc mà đường dẫn tương đối, thời gian sửa và kích thước trùng nhau. Khi thư mục mất kết nối hoặc thao tác liệt kê thất bại, chương trình có thể hiểu nhầm là tệp đã bị xóa. Nay một lượt quét thiếu dữ liệu trả `ok=false`, `error=incomplete_scan` và giữ lần cập nhật đã hoàn tất gần nhất. Hai thư mục gốc cùng tên có khóa và hạn mức riêng.

Ở chỉ mục thật, chỉ 1.186 trong 2.818 tệp có rowid trùng giữa bảng thông tin và bảng FTS5. Không thể lấy số ở bảng này để xóa trực tiếp ở bảng kia. Với tối đa 64 đường dẫn thay đổi, bản mới tra cột `rel_path` đã được FTS5 lập chỉ mục, đối chiếu chuỗi chính xác và giữ đủ mọi rowid trùng. Mỗi lần chỉ mở một truy vấn cụm từ. Đợt lớn hoặc đường dẫn ngoài điều kiện hỗ trợ vẫn dùng một lần quét chung. Không đổi lược đồ cơ sở dữ liệu.

## Kết quả đo

### X-Ray

Phép thử dùng bản sao 330 tệp Python của v44 cùng một hàm thử, thay đổi độ dài giá trị trả về 12 lần liên tiếp. Mỗi biến thể chạy trong một tiến trình riêng. Bản v43 mặc định trả kết quả cũ 12/12 lần trên cả hai máy. Để đo thời gian cho cùng kết quả đúng, phép đối chứng thứ hai chỉ bỏ ảnh chụp kho của v43 sau mỗi thay đổi, giữ lại các bản phân tích đã lưu.

- Windows, Python 3.11.7, trả đúng 12/12 lần ở cả v43 buộc làm mới và v44. Trung vị sau khi sửa lần lượt là 142,023 ms và 18,877 ms. Khi giữ nguyên mã, trung vị tăng từ 0,373 ms ở v43 mặc định lên 1,721 ms vì phải kiểm tra lại thông tin tệp.
- svhome, Python 3.14.4, trả đúng 12/12 lần ở cả hai biến thể làm mới. Trung vị sau khi sửa giảm từ 137,628 ms xuống 20,894 ms. Khi giữ nguyên mã, trung vị tăng từ 0,107 ms ở v43 mặc định lên 1,591 ms.

Đây là phép đo hàm X-Ray, chưa tính độ trễ gửi nhận MCP. Để lặp lại, chạy lệnh dưới đây từ thư mục kho mã, thay hai biến bằng thư mục chứa gói tương ứng.

```sh
python -I -B scripts/measure_xray_refresh.py --baseline "$V43" --candidate "$V44" --edits 12
```

### Cập nhật chỉ mục trên svhome

Dùng SQLite 3.46.1, mở nguồn chỉ đọc và tạo bản sao 85.073.920 byte trong tmpfs. Mỗi kịch bản có năm cặp thử, đảo thứ tự chạy luân phiên. Giới hạn cgroup là 512 MiB, một CPU, không dùng swap. Kiểm tra tải, nhiệt và độ trễ dịch vụ qua `peer_guard` trước và sau phép thử.

- Đợt sửa 12 tệp và bỏ 12 tệp có trung vị 130,78 ms ở v43 và 117,39 ms ở v44, giảm 10,2%. Bộ đếm lệnh SQLite theo bội số 10.000 lần lượt ghi nhận 40.000 và 20.000. Đỉnh bộ nhớ lớn nhất của tiến trình đo tương ứng là 30.584 và 30.616 KiB.
- Khi không đổi tệp, trung vị lần lượt là 79,58 ms và 79,35 ms. Sai khác nhỏ này chưa đủ để kết luận có cải thiện.
- Mỗi cặp đều khớp SHA-256 kết quả xếp hạng và đoạn trích cho từ khóa đánh dấu, `class` và `def`. Đã kiểm tra số tài liệu, đường dẫn tệp đã sửa và sự vắng mặt của các tệp đã bỏ.

Câu lệnh bên trong tiến trình đã được `peer_guard.reserve` cấp phép trên Linux là

```sh
python3 -I -B -S scripts/measure_code_search_updates.py \
  --database "$HOME/.chimera_ops/code_index.db" --package-root "$V43" \
  --baseline "$V43/chimera_tp/code_search.py" --candidate "$V44/chimera_tp/code_search.py" --pairs 5
```

## Kiểm tra gói triển khai

`ReleaseConductor.stage_release` và `receive_release` biên dịch, nhập thử và xác nhận đủ sáu công cụ MCP trước khi kích hoạt. SHA-256 của cây 330 tệp Python trên cả hai máy là `6072727cb0d6d899ff83e9071dbe4b168b92e2dd2b68521441d5e892b005487d`. Đã kiểm tra riêng `chimera_genesis.py` và giữ nguyên các tệp nhị phân của mỗi hệ điều hành. Gói mô tả sáu công cụ giảm từ 11.861 xuống 10.327 byte, giữ nguyên toàn bộ trường ngoài phần mô tả.

Windows có 115 kiểm thử qua, 4 bỏ qua trong các nhóm tìm kiếm, X-Ray, MCP, hook, giới hạn bộ nhớ, phát hành và bảo vệ máy chủ. Linux chạy thành công 13 kiểm thử hồi quy mới và 9 bài `test_peer_guard`, gồm cả ba bài dành riêng cho Linux. Một bài tạo liên kết tượng trưng trên Windows thiếu đặc quyền `WinError 1314`. Chưa chạy toàn bộ bộ kiểm thử của kho.

Sau khi kích hoạt qua systemd người dùng và Windows Task Scheduler, cả hai daemon trả đúng ba lần sửa liên tiếp và phát hiện hàm gọi mới qua MCP thật. Các truy vấn đơn và theo lô đều qua. Chỉ mục trên svhome giữ 2.818 tệp thuộc 26 kho, truy vấn thử trả đủ ba kết quả yêu cầu. Không có lần quay lui tự động nào trong hai đợt chuyển phiên bản.

Tại lần kiểm tra sau phép thử, đỉnh RSS từ lúc khởi động v44 là 54,21 MiB trên Windows và 66,08 MiB trên svhome. Đỉnh lịch sử của v43 trước đó là 246,18 và 81,53 MiB. Thời gian quan sát hai phiên bản khác nhau. Chưa thể quy các đỉnh cũ cho một nguyên nhân duy nhất hoặc xác nhận giới hạn 80 MiB trong 24 giờ.
