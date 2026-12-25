# Nano trên Chimera và Tquota · Kiểm chứng ngày 25/12/2026

## 1. Kết quả

Đã kích hoạt Chimera 18.0.0 bản `infra_r137_20261225_nano_local_dc28c482ba` và Tquota cục bộ với `TQUOTA_NANO_READS=1`. Hai dịch vụ đã qua kiểm tra liên thông, kể cả giao dịch sửa mã thành công, thất bại và khôi phục, còn mức tiết kiệm hạn mức thực tế và bài Forge hai mô hình vẫn chưa xác minh được.

## 2. Điều cần quyết định

Không có việc bắt buộc ngay. Nên giữ bản đang chạy, quan sát từ 3 đến 7 ngày làm việc tự nhiên, rồi đánh giá lại **độ phủ số liệu trước khi tính lợi ích chi phí**. Không đăng nhập bổ sung, không thay mô hình, không tự tắt plugin hay mở phiên mới. Chưa gửi yêu cầu Forge tới mô hình nào.

## 3. Cách sử dụng ngay

1. Vào [Cockpit cục bộ](http://127.0.0.1:12504/local), chọn **Phân tích → Đọc mã với Nano → Chi tiết theo phiên và cách tính**. Đọc số lượt đã phân loại và số dòng có đủ dữ liệu nhà cung cấp trước khi xem tỷ lệ.
2. Làm theo [hướng dẫn thao tác](../NANO_LOCAL_OPERATIONS.md) để đọc theo tên hàm, xem trước bản sửa, kiểm thử và truy hồi log. Dùng `sha256` của chính lần đọc đang sửa.
3. Xem [bằng chứng kỹ thuật](261225_NANO_LOCAL_EVIDENCE.json). Hồ sơ cục bộ đặt tại `%LOCALAPPDATA%\Tquota\nano-review-261225`. Tệp `nano-local-receipt.json` có danh sách bằng chứng và mã băm. Tệp `nano-test-scope.json` ghi lệnh, phiên bản và danh sách kiểm thử. Không cần khởi động lại.

## 4. Thay đổi và kết quả đo

### Dịch vụ và phạm vi

Dịch vụ ban đầu là Chimera r131, PID 12764, và Tquota PID 6744. Cả trước lẫn sau, relay đều báo bật ghi nhận lượt đọc. Phần thay đổi của relay nằm ở cách tổng hợp, đối chiếu và hiển thị. Tquota ban đầu nạp 385 tệp JS. Sau khi chuyển, PID 33952 phục vụ cả `12500` và `12504` với 386 tệp JS. Hai cổng trả HTTP 200, dấu vân tay khi khởi động khớp đĩa, tài sản giao diện đồng bộ và cả hai nhật ký usage, quota đều báo khỏe. Dấu vân tay rút gọn đổi từ `69d31455721a` sang `58708d87ad32`.

Chimera đi qua r132, r133 và r136 trước khi chốt r137, PID 43624 trên `9780`. r134 và r135 chỉ được chuẩn bị để thử. Bản cuối giữ nguyên tệp nhị phân, dùng 11 mô-đun Python có thay đổi so với r133. Mã băm cây phát hành cuối bắt đầu bằng `6c2cbd5f98acedaa`. Sáu công cụ MCP vẫn có mặt. Máy Linux không nằm trong đợt kích hoạt này.

Mỗi lần đổi Chimera đều kiểm tra tiến trình, chủ sở hữu cổng, việc đang chạy và bản mong muốn. Bước hội tụ r136 → r137 mất 9,312 giây. Tquota chuyển khi cả hai cổng báo không còn yêu cầu và mục đợi, không ép kết thúc. Quy trình chuyển kèm xác minh mất 11,829 giây. Có một mẫu kiểm tra kết nối cục bộ thất bại lúc khởi động lại. Không suy ra thời lượng mất kết nối từ hai khoảng thời gian này. Tiến trình giữ một địa chỉ khác trên cùng số cổng không bị chuyển.

### Bộ nhớ và thời gian

Đo độc lập bằng cùng chương trình HTTP trên cùng bộ tệp sau triển khai, 4 luồng × 4 vòng. Đỉnh r131 là 180,97 MiB, vượt ngưỡng và lệnh trả mã 1. Đỉnh r137 là 65,00 MiB, giảm 64,08%, mã 0. Lượt lặp trước đó cho kết quả 180,52 và 65,52 MiB. Khi thêm đọc log và diff, r137 đạt 71,64 MiB. Phép đo này gồm trình khách trong tiến trình thử, không cộng tiến trình con.

Bài mô phỏng dài tách riêng daemon, dùng 4 thư mục, thay đổi tệp, truy vấn, đọc hàm, kiểm tra trạng thái, thử sửa và chạy song song. Sau 3 vòng cùng tải, r133 đạt 84,26 MiB còn gói chuẩn bị cho r137 đạt 77,01 MiB. Chạy đủ 10 vòng với 492 mốc, gói này đạt 78,72 MiB. Còn khoảng 1,28 MiB dưới ngưỡng nghiêm ngặt 80 MiB. Một lần lặp với gói r136 đạt 76,07 MiB. Không thể bảo đảm mọi tải tương lai đều nằm dưới ngưỡng.

Đỉnh do Windows ghi nhận suốt đời tiến trình trước lúc đổi bản lần lượt là r131 108,20 MiB, r132 85,64 MiB, r133 95,96 MiB và r136 58,10 MiB. Trên r137 sau thử trực tiếp ghi nhận đỉnh 63,13 MiB. Tuổi tiến trình và khối lượng công việc khác nhau, nên chỉ dùng bài thử có kiểm soát để công bố mức giảm. Bộ nhớ riêng và bộ nhớ thường trú là hai số đo khác nhau.

Bộ quét mảng chuỗi JS giảm cấp phát tạm bằng cách giới hạn phần cần phân tích. Kiểm lại theo thứ tự cũ, mới, mới, cũ trên 988 tệp sau triển khai, tổng 18.938.633 byte, phát hiện 12 khối trong 7 tệp. Mã băm đầu vào và đầu ra khớp ở bốn lượt. Hai lượt cũ mất 3,780 và 3,783 giây. Hai lượt mới mất 1,818 và 1,641 giây, trung bình giảm 54,27%. Đợt trước khi thêm các tệp mới đã đối chiếu 978 tệp, 10 khối. Không trộn hai tập làm một phép so sánh.

Đo riêng cấp phát Python bằng `tracemalloc` trên dữ liệu Unicode, cùng kết quả đầu ra. Đỉnh cho log dài giảm 19,60 xuống 0,26 MiB, trang mã đã có chỉ mục 18,03 xuống 4,03 MiB và định vị vùng sửa 24,03 xuống 2,13 MiB giữa hai ứng viên. Đây là cấp phát của bước xử lý riêng lẻ.

Độ trễ `post_tool_use` từng có mẫu 15,922 ms khi chạy hồi quy. Tệp `tool-log-ymCbmC` lưu mẫu đó. Đợt đo riêng xen kẽ hai bản có 200 mẫu mỗi bản. r133 có p95 1,673 ms và cực đại 3,294 ms. r137 có p95 1,590 ms, p99 1,747 ms và cực đại 2,224 ms. Không dùng kết quả này để cam kết mọi lượt dưới 5 ms.

### Đọc tệp và sửa chính xác

So sánh hai cách truy cập trên **cùng r137 và chính xác cùng tệp**. Các tính năng `nano_zoom` và `focus_outline` đã có từ v5.1. Các con số sau kiểm chứng giá trị của cách đọc đó, không tính thành cải thiện mới của r137 so với r131.

- `processResponsesRequest` trong `server.js` có 5.806 dòng tính cả hai đầu, từ 2115 đến 7920. Đọc hết cần 65 trang. Để đến đoạn 7125–7184, phương án tuần tự gồm tóm tắt, tìm tên và 56 trang, tổng 58 lượt, 647.531 byte RPC. Dùng `where=readUpstreamText` rồi chọn mốc chỉ cần 2 lượt, 10.265 byte, giảm 98,41%.
- `main` tới đoạn 14331–14390 giảm từ 15 lượt và 157.819 byte xuống 2 lượt và 8.841 byte, giảm 94,40%.
- `extractLastPromptText` ở `optimizer.js`, dòng 104–127, giảm từ 3 lượt và 8.774 byte xuống 1 lượt và 3.140 byte, giảm 64,21%.

Kiểm thêm `optimizer.js`, `server.js`, `admin-ui.js`, `dashboard.py`, `hook_router.py` và `remote_mobile_ui.py` qua HTTP. Cả sáu đoạn chọn khớp nguồn. Phản hồi tóm tắt đầu tiên cao nhất 4.083 byte RPC. Với bộ mã hóa cục bộ `o200k_base`, cả sáu tệp có 644.257 token. Sáu bản tóm tắt, sáu kết quả tìm và sáu đoạn chọn có lần lượt 2.271, 59 và 764 token nội dung. Các đoạn mẫu không chứa toàn bộ chức năng của sáu tệp và chưa gồm phí giao thức.

Mới trong đợt này, `chimera_atomic_patch` nhận đúng tên khai báo, SHA-256 của bản vừa đọc và tùy chọn `section`. Kiểm tra vị trí trước ghi và hình dạng cú pháp sau sửa. Chặn bản cũ, tên trùng, dòng dùng chung hoặc khối bị cắt. `turn_transaction` có thể chạy kiểm thử, phục hồi nguyên vẹn khi thất bại và báo xung đột thay vì ghi đè thay đổi đồng thời.

Bộ thử BOM trên chính hai bản phát hành tái hiện 8 lỗi và 10 ca đạt ở r133. r137 đạt 18/18. Thử trên tệp nhỏ và lớn, giữ BOM UTF-8, xuống dòng CRLF và ký tự tiếng Việt. Trên dịch vụ thật, giao dịch thất bại đã hoàn nguyên từng byte, giao dịch đúng ghi chính xác, bản sửa dựa vào SHA cũ bị từ chối. Tệp mẫu JS, MJS, CJS, TS, MTS, CTS và TSX đều qua kiểm tra ghi, giữ byte và chặn đổi tên. Sáu định dạng đầu được Node thực thi cho kết quả 5. TSX chỉ kiểm tra cú pháp và byte đã ghi.

### Log, diff và giới hạn của giao thức

`nano_test_zoom` trả bản tóm tắt 360 byte từ log mẫu 9.274 byte. Đọc lại 13 trang khớp từng byte. `nano_diff_zoom` trả đối tượng JSON gọn 585 byte từ diff 361.101 byte, 2 tệp, 9 khối thay đổi. JSON mặc định của lệnh CLI dài 630 byte. Đọc lại đủ 288 trang trên r137, trang lớn nhất 1.485 byte theo JSON gọn. Thử dùng mã tham chiếu cũ sau khi thay đổi diff đã bị chặn. Giới hạn 1.500 byte áp dụng cho từng đối tượng kết quả, không bao gồm toàn bộ khung RPC.

Có 5.476 trong 5.479 dòng xóa khớp nguyên văn tại đích sau chuẩn hóa xuống dòng. Đây là bằng chứng văn bản. Bộ phân tích không kết luận có khai báo chuyển vị theo cây cú pháp cho mẫu này, còn 8 khối chưa phân tích được. Tóm tắt không chứng minh tương đương hành vi.

Lúc ban đầu, xem trước sửa JS bị từ chối vì relay chưa có `patch.mjs`. Đã kiểm tra lại khi cả hai dịch vụ nạp đủ. Một lỗi khác chỉ xuất hiện khi chạy `nano_review.py diff` trực tiếp từ thư mục khác. Đã tái hiện bằng kiểm thử, sửa đường nạp mô-đun kề tệp, kiểm lại với Python cô lập và so đối tượng JSON với cách gọi mô-đun. Bản vá này là khác biệt duy nhất trong mã dịch vụ giữa r136 và r137.

Với log thật của lượt kiểm tra Node, công cụ giữ mã thoát 0 và bản gốc 16.085 byte. Thử riêng mã 7 xác minh lệnh con không bị chạy lại. Cờ `nano_test_zoom` của `chimera_commit_verify` dùng được qua yêu cầu MCP trực tiếp, chưa có trong lược đồ cấp cao của trình khách. Cách dùng có tính tương thích cao là hai thao tác đọc trong `chimera_xray_batch` hoặc `tool-log.mjs --nano-test`.

### Đo lường và quyết định kiến trúc

Đã sửa việc loại toàn bộ tệp chỉ vì có nhiều kích thước. Đếm mỗi cặp nguồn và kích thước có đọc đích một lần, khử lượt phát lại, tính cả chi phí điều hướng. Bỏ những nguồn chứa đọc thô, thiếu đo đạc hoặc mâu thuẫn. Hai lần sửa cùng kích thước có thể gộp. Đây là kịch bản so sánh nội dung.

Bộ tổng hợp đọc ảnh chụp SQLite và kho lưu trữ đã xác minh, ghép theo cặp nhà cung cấp và phiên. Chỉ nhận số đầu vào và đầu ra có nguồn `upstream` và nhóm `verifiedRequestTotals`. Giữ thiếu cache là `null`. Cockpit hiển thị độ phủ và phân nhóm Nano, đọc thô, hỗn hợp, khác. Một dòng sự kiện có thể lặp lại lượt đọc trước. Một phiên cũng chứa việc khác. Kết quả tổng hợp không gắn mã phiên, tên nhà cung cấp, đường dẫn nguồn hay mã lệnh vào phản hồi quản trị. Số liệu cụ thể của người dùng ở ngoài kho.

Kiểm kê sáu công cụ Chimera cho kết quả 10.793 xuống 10.744 byte, 3.138 xuống 3.126 token `o200k_base`. Chỉ giảm 12 token trong phần định nghĩa được đo. Chưa có căn cứ quy 5.000–15.000 token tiết kiệm mỗi lượt cho toàn bộ plugin. Bộ tính hòa vốn trả `unknown` khi thiếu chi phí dựng lại hoặc giá cache. Không bật chuyển phiên tự động.

Bộ phân tích Acorn tìm được 24 khối dài 80–300 dòng trong `processResponsesRequest`. Ít nhất 19 biến phụ thuộc, khối xếp đầu có 34. Trong `admin-ui.js` thấy 24 khối, ít nhất 4 phụ thuộc, một cảnh báo phân tích script nhúng, không có khối vừa không ghi biến ngoài vừa không có ràng buộc điều khiển. Chưa tách hai tệp. Quyết định này giữ phạm vi thay đổi nhỏ cho tới khi tần suất đọc và kiểm thử độc lập ủng hộ một lần tách cụ thể.

## 5. Mức kiểm chứng và cách quay lui

Python 3.11.7, Node v24.19.0, tiktoken 0.14.0, Chromium 130.0.6723.31. Kho Chimera có HEAD `7efd47ae40a6`, kho Tquota `9fcf4afbc616`. Các thay đổi ở cây làm việc cục bộ. Không commit, push hay xuất bản. Hai bản vá có 24 và 16 tệp mã, script và kiểm thử, lần lượt gồm 15 và 10 tệp mới. [Danh sách từng tệp](261225_NANO_LOCAL_EVIDENCE.json) có mã băm sau sửa. Tài liệu được kiểm tra riêng. Các chỉnh sửa ngoài phạm vi và vùng chờ Git được giữ nguyên qua lần chuyển bản.

- Python chạy `python -m pytest -q -rs --tb=short` với 54 tệp. 811 ca và 7 kiểm tra con đạt, bỏ qua 2 ca liên kết trên Windows và Linux, mã 0. Chạy lại qua `chimera_commit_verify` với đường dẫn bộ chuyển đổi JS rõ ràng, 72/72 ca đạt, mã 0. Đợt đầu của nhóm này thiếu biến đường dẫn nên bỏ qua 5 ca.
- Node chạy toàn bộ bộ thử trong bản sao đúng mã nguồn. 4.969 đạt, 0 lỗi, 9 bỏ qua. Đợt bổ sung 28/28 đạt, bao gồm 4 ca bị bỏ qua do điều kiện chạy. Các ca còn lại liên quan quyền tạo liên kết Windows, quyền POSIX và tín hiệu tiến trình. Chạy lại 12 tệp tại kho thật với `node --test --test-concurrency=2` và đường dẫn trình đọc, 157 đạt, 1 bỏ qua, mã 0. Các tập có giao nhau. Dòng báo lỗi SQLite trong nhật ký bộ đầy đủ đi kèm bài giả lập khóa và phục hồi đã đạt.
- Hai bộ kiểm thử đột biến bắt được 48/48 thay đổi được lấy mẫu trong từng mô-đun đo. So sánh CLOCK với mô hình tham chiếu qua 1.000.000 thao tác đạt. Forge cục bộ khớp 336 trường hợp, phát hiện 29/29 đột biến và chặn 12/12 phép thử vượt quyền vai trò. Đây là thử nghiệm cục bộ. Kiểm tra danh mục Neon vẫn trả 0 mô hình chọn được.
- Playwright kiểm tra trước và sau tại 1440×900, 1366×768, 390×844 và 360×800. Bấm cập nhật và mở chi tiết, HTTP 200, `private, no-store`, không có lỗi JavaScript hoặc tràn ngang trong thẻ Nano. Hai giao diện sáng, tối đã được kiểm. Ảnh nguyên thẻ mở rộng trên điện thoại dùng cùng chiều rộng với chiều cao chụp lớn hơn.
- Đóng gói bằng `python -B stage59.py stage`, thử quay lui bằng `python -B epoch59.py rehearse --pid 39060` và chuyển bản qua `python -B epoch59.py apply --pid 39060`, đều mã 0. Tquota dùng `python -B relay_release57.py apply --pid 6744 --window 180` và `python -B relay_release57.py verify`, mã 0. PID nêu ở đây là lịch sử, không dùng lại các lệnh áp dụng.

### Khôi phục có kiểm soát

Vào thư mục hồ sơ cục bộ. `python -B verify_receipts60.py` kiểm tra tệp hiện hành và bản đảo theo đúng mã băm, không khởi động lại dịch vụ. Mốc quay lui gần nhất của Chimera là r136. Trước khi thao tác, lấy PID bằng beacon và kiểm tra bản hiện tại vẫn là r137. Khi cần và được phép, chạy `python -B epoch59.py revert --pid <PID-hiện-tại>` cho r137 → r136. Sau bước này, nếu cần bỏ cả tính năng mới, kiểm lại bản r136 và PID mới rồi dùng `epoch58.py revert` về r133. Chỉ quay lui Tquota sau khi xác nhận các chức năng phụ thuộc của Chimera đã được xử lý.

Tquota có bản lưu `relay-6744-sources.zip` gồm 388 tệp và bản vá `candidate55-relay.patch`. `python -B relay_release57.py revert --pid <PID-hiện-tại> --window 180` kiểm tra băm, chờ rảnh và chuyển có kiểm soát. Khi có thay đổi ngoài dự kiến, dừng và đối chiếu thay đổi thay vì ghi đè. Không khôi phục cơ sở dữ liệu từ gói mã nguồn. Quay lui bản chạy và đảo mã tại kho Chimera là hai thao tác riêng. Đã diễn tập trên bản sao và kiểm tra khả năng đảo mã, chưa thực hiện quay lui thật trên hai dịch vụ khỏe.
