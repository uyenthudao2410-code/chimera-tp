# Nano v5.1 trên Chimera Windows · 25/12/2026 (UTC+7)

Chimera 18.0.0 đã chuyển từ `infra_r130_20261224_nano_d71b852b51` sang `infra_r131_20261224_nano_5bbb560fb7`. Mục tiêu là giảm lượng mã phải nhận để tìm đúng một đoạn và kiểm chứng nội dung từng trang. Phép thử đã xác nhận lợi ích cho ba đích cụ thể. Chưa có dữ liệu để quy đổi sang phần trăm hạn mức 5 giờ hoặc 7 ngày.

## Bằng chứng trước và sau

Hai lần đo HTTP tới cổng 9780 dùng cùng ảnh chụp tệp UTF-8. `server.js` có 741.382 byte và SHA-256 `bba3d5208b40d668ee3ae0ecd63903575772c288b790f03bee8be2431724a055`. `optimizer.js` có 174.670 byte. Mỗi đường đọc đầy đủ bắt đầu bằng tóm tắt rồi tìm tên, tiếp theo là các trang `focus` liên tiếp với cùng SHA. Đơn vị là byte thân phản hồi JSON-RPC gồm cả biểu diễn văn bản và cấu trúc. Byte của nội dung được báo riêng.

- `processResponsesRequest` từ dòng 2.113 đến 7.772 có 5.660 dòng tính cả hai đầu. 63 trang ghép lại khớp 296.404 byte mã. Đọc toàn bộ tăng từ 717.075 lên 727.285 byte RPC, thêm 1,42%.
- `main` từ dòng 13.072 đến 14.598 có 1.527 dòng. 15 trang ghép lại khớp 70.891 byte mã. Đọc toàn bộ tăng từ 178.628 lên 181.118 byte RPC, thêm 1,39%.
- `extractLastPromptText` từ dòng 104 đến 127 có 24 dòng. Một trang khớp 772 byte mã. Quy trình ba lượt dùng 9.044 byte trước và 9.048 byte sau. Khi đã biết tên, `nano_zoom` trả đúng hàm trong một lượt 3.230 byte.

Thông tin về dòng bị cắt và giới hạn từng trang làm tăng kích thước phản hồi khi đọc trọn hàm lớn. Nội dung ở cả ba hàm đều khớp từng byte sau chuẩn hóa CRLF và CR thành LF. Mốc dòng trong báo cáo chỉ áp dụng cho ảnh chụp nêu trên. Cùng thời gian đó, kho relay còn có chỉnh sửa khác. Khi kiểm tra trên nguồn đang phục vụ, dung lượng `server.js` là 744.332 byte.

## Đọc đến đúng đích trên cùng r131

Để tránh so sánh đọc trọn hàm với đọc một đoạn rồi coi hai việc là một, công cụ [verify_nano_zoom.py](../../scripts/verify_nano_zoom.py) đo thêm hai đường trên cùng bản phát hành. Đường tuần tự chỉ tính đến trang bao trùm dòng cuối của đoạn đích, kể cả chi phí tóm tắt và tìm tên. Đường còn lại được cung cấp tên hàm và từ khóa mốc khi cần. Công cụ vẫn đọc các trang còn lại để kiểm tra tính toàn vẹn nhưng loại chúng khỏi chi phí tới đích.

- Tìm `readUpstreamText` trong `processResponsesRequest`, đoạn 7.058–7.117. Tuần tự cần 57 lượt và 642.662 byte. Lọc bản đồ rồi lấy đoạn cần 2 lượt và 11.581 byte, giảm 98,20%. Phần mã nhận được ở đoạn đích có 4.076 byte.
- Tìm `runIdleRotation` trong `main`, đoạn 14.277–14.336. Tuần tự cần 15 lượt và 159.165 byte. Hai lượt có lọc dùng 9.021 byte, giảm 94,33%. Đoạn đích có 2.798 byte mã.
- Lấy toàn hàm `extractLastPromptText`. Quy trình tuần tự cần 3 lượt và 9.044 byte. Một lượt theo tên cần 3.230 byte, giảm 64,29% và trả cùng 772 byte mã.

Các tỷ lệ này chỉ so với quy trình tuần tự đã định nghĩa. Người biết trước dòng cần đọc có thể dùng ngay một đoạn dòng. Chưa đo chênh lệch với mọi cách tìm kiếm, thời gian cả phiên, bộ nhớ đệm đầu vào của nhà cung cấp hay chi phí lập luận.

## Thay đổi có thể quan sát

Trước đây hook chỉ gợi ý, tên trùng có thể gây lỗi, và hàm dài phải đi qua nhiều trang. Bản này thêm thao tác `nano_zoom` trong `chimera_xray_batch`, chọn ứng viên bằng dòng, trả `focus_outline` cho hàm trên 150 dòng và đọc `section` tối đa 60 dòng kèm SHA-256. `nano_projection` với `focus` vẫn cho phép đọc nguyên hàm. Nhánh Python bổ sung dấu hiệu tuyến HTTP có phương thức và f-string. Tên tuyến tạo lúc chạy vẫn có thể thiếu.

Đã gọi trực tiếp `chimera-hook.exe codex_pre_tool_use` trên cả hai kho. Tệp lớn được chuyển sang tóm tắt khi đọc rộng lần đầu. `server.js` nhận 1.116 byte phản hồi trong 317,97 ms và `hook_router.py` nhận 1.430 byte trong 181,23 ms. Đọc theo dòng và thử lại nguyên tệp trong 30 giây đều đi qua. Bản sao ngoài hai gốc chỉ nhận gợi ý. Đây là bảy lần thử riêng lẻ, không phải thống kê độ trễ dài hạn.

Đã thử `.ts`, `.tsx`, `.mts` và `.cts` trên daemon thật với mẫu tạm chứa ba khai báo trùng tên. Cả bốn trả đủ ba ứng viên, định vị đúng dòng số 4 và trả đúng khai báo `Card` ở dòng 6. Việc phân tích TypeScript dựa vào Babel Parser 7.28.5 cài riêng ở relay để giữ thông tin kiểu và hỗ trợ JSX.

Cache tăng từ 512 KiB với 16 tệp lên tối đa 2 MiB với 48 tệp. Sau khi ghi thành công qua `chimera_atomic_patch`, daemon có thể lập chỉ mục nền cho một tệp đủ điều kiện từng được đọc. Khi yêu cầu xác minh tự động, daemon chờ kết quả đạt trước khi lập chỉ mục. Không có cam kết mọi lần đọc sau chỉnh sửa đều trúng cache. Cơ chế này và cờ chuyển hướng được bật riêng cho hai gốc trong hồ sơ máy. [Hướng dẫn vận hành và tắt từng tính năng](../NANO_TOURNAMENT.md) mô tả giới hạn.

Đã kiểm tra thêm trên r131 bằng dữ liệu Python tổng hợp có Unicode, 43.724 byte. Lần đọc đầu trả `cache_hit=false`. Bản vá thay một giá trị qua `chimera_atomic_patch` với `auto_verify=true`, lệnh `python -m py_compile` thoát 0. Ở lần đọc đầu sau đó, daemon trả `cache_hit=true` và đúng giá trị mới. Yêu cầu kèm SHA-256 cũ trả `source changed`. Biên nhận lưu tại `prewarm-live.json`. Đây là một lần xác minh hành vi, chưa chứng minh được độ trễ bình quân sau mọi bản vá.

Báo cáo quét Python cũ vẫn còn trong Git. Đã bổ sung mẫu loại trừ trong `docs/reports/.ignore` và `.antigravityignore`. Kiểm tra tệp theo tên rõ ràng khi cần. Công cụ không tuân theo các tệp cấu hình này vẫn có thể đọc toàn văn.

## Phát hành và kiểm thử

Nguồn nền `c5a7990`, thay đổi Nano `5bbb560fb72378221564e8c22c953d4b15b7d475`. Cây phát hành có 397 tệp Python và giữ nguyên thành phần nhị phân. Chỉ thay `hook_router.py`, `mcp_catalog.py`, `nano_projection.py` và `streamable_mcp.py` dưới `chimera_tp/omega_spine`. Các thay đổi song song ở lớp điều khiển từ xa nằm ngoài bản này.

Quy trình đối chiếu SHA-256 cây nguồn và tệp kê khai riêng biệt. Lần kiểm tra đầu phát hiện dùng sai loại mã băm và dừng trước chuyển dịch vụ. Sau khi đối chiếu lại, kiểm tra thư mục chờ, tác vụ Windows, phiên đang hoạt động, chạy thử chuyển phiên bản và kích hoạt đều đạt. Dịch vụ đổi từ PID 36352 sang 12764. Biên nhận `current`, `rolled_back=false`, không có phát hiện khi kiểm tra lại. Đã thử giao diện remote và đường trạng thái RTC trên loopback. Chưa diễn tập dừng dịch vụ đang tốt để chuyển ngược. Bản r130 vẫn được xác minh và giữ làm đích quay lui.

- SHA-256 cây r131 là `5a4d80a6fa04da86930cf92c5d7c1ea453b379e8f672bba409af2f6f601f50d3`. SHA-256 tệp kê khai là `86f6aae3745f8f8061523e0e3abea53a453fa0e56573a9e9178aa5319a74eb21`.
- Python 3.11.7. Đợt hồi quy trước kích hoạt đạt 410 ca và 11 kiểm tra con, bỏ qua một ca liên kết Linux. Đợt sau kích hoạt dùng 15 tệp pytest, đạt 155 ca và 7 kiểm tra con, bỏ qua một ca do thiếu quyền tạo symlink Windows. Hai tập chồng lấn, không cộng số ca. Cả hai lệnh kết thúc với mã 0.
- Kiểm tra công cụ đo có ca từ chối byte sai, con trỏ sai, biên nhận sai và phân đoạn Unicode. Ca đầu tiên so nhầm kích thước toàn khung giữa hai tên thao tác. Đã tách so sánh mã nguồn khỏi phí khung và chạy lại đạt.
- `scripts.verify_nano_projection` chạy trên `optimizer.js`, `dashboard.py` và `server.js` đang dùng, khớp 3/3. Phản hồi tóm tắt cao nhất 4.060 byte JSON-RPC. Không cần biên dịch lại mã máy. Các lệnh dựng gói, xác minh và chuyển qua ReleaseConductor cùng watcher trả mã 0 ở lần cuối.
- Danh mục vẫn có 6 công cụ. Mảng định nghĩa qua `json.dumps` mặc định có 10.793 byte so với 10.795 trước đây. Phản hồi `tools/list` còn có phần bao, đo được 10.843 byte. Khi kiểm tra, bộ nhớ thường trú là 48,28 MiB, đỉnh Windows ghi nhận từ lúc khởi chạy là 64,92 MiB. Giới hạn của dự án áp cho tiến trình daemon, không cộng tiến trình phân tích ngắn hạn.

## Chạy lại

Xem [hướng dẫn chi tiết](../NANO_TOURNAMENT.md). Những lệnh sau dùng nguồn hiện tại. Để đối chiếu mốc dòng cũ, thay đường dẫn tệp bằng ảnh chụp trong thư mục bằng chứng cục bộ.

```powershell
$relay = 'E:\DEV\Chung\.ch-relay\local-relay'
python -m scripts.verify_nano_zoom "$relay\src\server.js" processResponsesRequest --where readUpstreamText --port 9780
python -m scripts.verify_nano_zoom "$relay\src\server.js" main --where runIdleRotation --port 9780
python -m scripts.verify_nano_zoom "$relay\src\optimizer.js" extractLastPromptText --port 9780
python -m pytest -q -rs tests/test_crlf_noosphere_hooks_20261129.py tests/test_exocortex_hooks_wire.py tests/test_hook_zero_scan_accel.py tests/test_mcp_catalog.py tests/test_nano_projection.py tests/test_nano_tournament.py tests/test_omega_spine_csharp_akashic.py tests/test_omega_spine_mcp_hooks.py tests/test_omega_spine_native_hook.py tests/test_omega_spine_release_conductor.py tests/test_tala_frontier.py tests/test_wave3b_hook_hygiene_and_output_diet.py tests/test_wave6_atomic_patch_and_8kb_antispill.py tests/test_windows_peak_ram_and_hook_latency.py tests/test_verify_nano_zoom.py
```

Các tệp `rpc-before.json`, `rpc-after.json`, `rpc-same-target-live.json`, `projection-release51.json` cùng ảnh chụp mã được lưu ở `%LOCALAPPDATA%\Tquota\nano-check-261224-v51`. Không đưa ảnh chụp nguồn, nhật ký cá nhân hoặc bằng chứng chi tiết dung lượng lớn vào Git.
