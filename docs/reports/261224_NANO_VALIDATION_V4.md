# Nano v4 · Kết quả kiểm chứng tại máy Windows

**Đã xác nhận công cụ đọc rút gọn và quy trình đánh giá ứng viên trên mã nguồn cục bộ.** Bốn tệp lớn có 598.629 token khi đọc toàn văn. Danh mục tương ứng có 24.017 token, giảm 95,99%. Dùng danh mục để tìm đúng đoạn cần đọc. Quyết định áp dụng `clock.js` vào ứng dụng đang phục vụ vẫn để mở vì chưa chứng minh được lợi ích khi chạy thật.

## Đọc bốn tệp qua MCP

Đo bằng `tiktoken 0.14.0` với bảng mã `o200k_base`, cùng cách đếm cho cả hai vế. Các con số chỉ gồm phần văn bản. Không tính chi phí gói JSON, thao tác gọi, đọc thêm nội dung tại vùng chọn, cache thanh toán hay số lượt đọc thực.

- `admin-ui.js` từ 211.264 xuống 6.106 token qua 6 trang, gọn 34,60 lần.
- `server.js` từ 172.959 xuống 3.253 token qua 3 trang, gọn 53,17 lần.
- `remote_mobile_ui.py` từ 149.533 xuống 9.130 token qua 7 trang, gọn 16,38 lần.
- `dashboard.py` từ 64.873 xuống 5.528 token qua 4 trang, gọn 11,74 lần.

Đã đối chiếu ghép trang và nội dung cache với lần đọc toàn danh mục qua Python. Đã khởi tạo riêng một daemon thử nghiệm trên địa chỉ loopback với cổng tạm, đọc chính bốn tệp qua HTTP MCP, xác thực mã băm đầu vào và độ dài ghép đủ 20 trang. Từng tệp có 24.027, 11.748, 31.300 và 16.205 byte danh mục. Tiến trình thử dùng 40,89 MiB trước lần đọc đầu, 43,70 MiB sau lần cuối, đỉnh working set 50,98 MiB. Số đo này không bao gồm tiến trình con phân tích cú pháp, không đại diện cho tải dài hạn. Daemon thử đã đóng.

Trình phân tích hỗ trợ tên hàm, phương thức, một số khai báo xuất và đường dẫn HTTP viết trực tiếp. JS trong thẻ script được phân tích khi ánh xạ được về dòng nguồn. Chuỗi tạo động, nhánh tải plugin và mã sinh lúc chạy vẫn cần kiểm tra bằng nội dung gốc. Thao tác mới là `nano_projection` trong `chimera_xray_batch`, chọn dùng khi cần. API cũ và danh mục sáu công cụ không đổi. Daemon đang phục vụ tại cổng 9780 báo `Unsupported xray op: nano_projection` khi kiểm tra. CLI dùng được từ thư mục làm việc hiện tại. Chưa khởi động lại hoặc thay thế dịch vụ.

[Bản đo token, mã băm và số trang](261224_NANO_PROJECTION_V4.json) · [Hướng dẫn chạy CLI, MCP và kiểm tra lại](../NANO_TOURNAMENT.md)

## Kiểm tra Python và Windows

Từ mã nền `d22fa88c8062` và các thay đổi có sẵn, đã kiểm tra bằng Python 3.11.7, pytest 9.1.1, Chimera 18.0.0, Node 24.19.0 và Acorn 8.19.0. Các lệnh `python -m py_compile` và `python -m ruff check --select F` trên 8 tệp Python đã sửa đều trả 0. Lượt `python -m pytest -q --disable-warnings --tb=short` trên 14 tệp liên quan đạt 241 ca và 11 kiểm tra con trong 40,58 giây, mã thoát 0. Danh sách đối số đầy đủ và mã băm nằm trong [hồ sơ kiểm chứng](261224_NANO_EVIDENCE_V4.json). Đây là bộ thử chọn theo phạm vi sửa. Chưa chạy toàn bộ 253 tệp thử Python hoặc đóng gói bản phát hành.

Trong lượt đầu, Python cô lập không tìm thấy pytest cài theo tài khoản người dùng. Công cụ hiện truyền đúng thư mục đã hoạt động từ tiến trình cha, giữ chế độ cô lập và không thực thi lại tệp .pth. Lỗi nạp công cụ được đánh dấu chưa xác minh. [Lượt cuối](261224_NANO_PY_MUTATIONS_V4_FINAL.json) chạy hai tiến trình, hai đối chứng đều qua năm ca, 12/12 đột biến khả dụng của hàm `mutation_gate` được phát hiện. Tệp không có hậu tố `_FINAL` ghi lại lỗi nền trước khi sửa.

Lượt kiểm tra mở rộng từng lỗi ở ca giữ ký tự CR cuối tệp. Chạy lặp đã xác nhận `WinError 32` tại thao tác thay tệp. Cơ chế ghi nguyên tử thử lại tối đa năm lần sau lần đầu, tổng thời gian ngủ tối đa 155 ms, chỉ cho lỗi chia sẻ hay khóa 32 và 33. Nếu nhận diện hoặc thông tin kích thước, thời điểm sửa tệp đích thay đổi trong lúc đợi, thao tác dừng. Ca tái hiện qua 25 lần liên tiếp. Các ca kiểm tra thử lại, từ chối lỗi quyền, giữ nội dung của bên khác, dọn tệp tạm và hoàn tác giao dịch đều qua.

## Kết quả phân tích tĩnh

[Báo cáo Python](261224_NANO_PY_SCAN_V4_FINAL.json) ghi nhận 398 tệp nguồn, 11.366.310 byte, 253 tệp thử và không có lỗi phân tích cú pháp. Từ hai điểm vào `chimera_tp.cli` và `chimera_tp.__main__`, có 326 tệp tiếp cận được, 71 tệp chỉ có đường dẫn từ bộ thử và 1 tệp chưa rõ là `chimera_tp/platform/mmcss.py`. Cả 20 tệp dưới `legacy/` có đường đi từ hai điểm vào, 19 tệp có bí danh tương thích. Có 10 tệp chứa nhập động. Không dùng kết quả này làm lý do xóa mã. Ví dụ, hai CLI công cụ kiểm định mới cũng có thể chỉ được thấy từ bài thử khi tính theo hai điểm vào trên.

## Đối chiếu Tquota

[Báo cáo Node và CLOCK](E:/DEV/Chung/.ch-relay/docs/reports/261224_NANO_VALIDATION_V4.md) ghi lại chín lỗi cũ, lỗi tranh khóa lúc khôi phục, hai lượt đầy đủ trên 473 tệp và hai lượt bổ sung trên 13 tệp. Mỗi lượt đầy đủ có 4.903 ca đạt, 6 ca bỏ qua, 0 lỗi. Mỗi lượt bổ sung đạt 176/176. Mã thoát đều là 0.

[Đánh giá độc lập cuối](E:/DEV/Chung/.ch-relay/docs/reports/261224_NANO_FORGE_V4.json) phát hiện 46/48 đột biến của lớp và 44/48 của toàn module. Hai phạm vi đạt yêu cầu 90% để xem xét. [So sánh một triệu thao tác](E:/DEV/Chung/.ch-relay/docs/reports/261224_NANO_COMPARISON_V4.json) không thấy sai khác. Ứng viên tiết kiệm 403 token mỗi lần đọc toàn khai báo nhưng phép đo tốc độ trả về `noise`. Dữ liệu 30 ngày có 0 quan sát khớp và 3 tín hiệu CPU không gắn được với tệp. Chưa tính được mức tiết kiệm tháng hay ngày hoàn vốn.

## Giới hạn bàn giao

Không ghi lưu lượng người dùng, không bật ghi số liệu trên relay thật, không thực hiện phiên tạo mã với Astra hoặc Neon. Công cụ Forge cục bộ đánh giá ứng viên được cung cấp bằng biên nhận có chữ ký, giữ kết quả để duyệt. Các luồng SSE dùng 100 mẫu giả lập và hồ sơ V8 dùng 40 ca trong phòng thử. Chưa có quan sát bảy ngày trên tải thật. Không thay `src/clock-cache.js`, không đăng ký tự áp dụng bản vá, không khởi động lại dịch vụ, không commit, push hoặc deploy. Mã nguồn và báo cáo còn ở thư mục làm việc.
