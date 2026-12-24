# Chimera Nano v5 · Nghiệm thu tại máy ngày 24/12/2026

Chimera 18.0.0 phục vụ trên cổng 9780 từ bản `infra_r130_20261224_nano_d71b852b51`. Lượt đọc thật từ Desktop đã đi qua MCP và Tquota tới bộ tổng hợp cục bộ. Đây là kiểm chứng đường đi dữ liệu. Cần thêm dữ liệu sử dụng tự nhiên trước khi kết luận lợi ích kinh tế. Bài sinh mã bằng hai mô hình vẫn chờ Neon.

## Trạng thái vận hành

Mốc v4 là `82d09aa`. Các bản `727f8f5`, `f73faa1` và `d71b852` bổ sung chỉ mục tóm tắt, tìm tên, gợi ý PreToolUse, các điểm vào phụ và danh sách kiểm tra Windows. Bản `62d0ab2` thêm kiểm chứng trước khi gọi mô hình. Bản `9defa85` chỉ sửa cách cô lập biến môi trường trong kiểm thử.

Đã biên dịch trước và kích hoạt bản phát hành riêng qua ReleaseConductor. `DESIRED_RELEASE.json` và `RELEASE_RECEIPT.json` thống nhất epoch, mã băm cây và manifest. PID 36352 cùng phiên Windows. Cả sáu tệp nguồn thay đổi trong gói v5 khớp SHA-256 với kho. RSS khi kích hoạt 46,31 MiB, mẫu lấy sau đó 33,48 MiB. Đây là hai thời điểm đo, chưa xác lập đỉnh dài hạn. Bản quay lui `infra_r129_20261224_nano_f73faa1df1` còn trên đĩa. Không khởi động lại Windows và không thực hiện quay lui.

Bốn phép kiểm tra trả HTTP 200 gồm GET trên `/.well-known/chimera.json`, `/remote`, `/remote/rtc/status` và POST JSON-RPC `tools/list` trên `/mcp`. Có sáu công cụ, gồm `chimera_xray_batch`. GET đơn thuần trên `/mcp` trả 405.

## Kết quả đọc mã

[Bằng chứng bảy tệp](261224_NANO_PROJECTION_LIVE_V5_FINAL.json) đo qua HTTP tại daemon Windows. Tổng dung lượng 2.857.600 byte. Bảy bản tóm tắt đều một trang, gói trả về lớn nhất 4.087 byte kể cả vỏ RPC, nằm trong ngân sách 4.500 byte. Mỗi tệp được chọn một ký hiệu để tìm, đọc và đối chiếu với dòng nguồn. Cả bảy đều khớp trong một trang. Mã băm kiểm tra lần cuối khớp với cả bảy tệp trên đĩa.

- Tổng chỉ mục có 1.860 mục. Bản tóm tắt hiển thị 266, lược 1.026 khai báo và bỏ 568 phép gán. Một trang tổng quan không chứa toàn bộ mã.
- Đếm bằng `o200k_base` thu được 724.357 token toàn văn, 2.543 token tóm tắt, 64 token kết quả tìm và 935 token vùng mã. Tổng nội dung của một chuỗi tóm tắt, tìm, đọc cho mỗi tệp là 3.542 token, tương ứng 57.852 byte RPC cho bảy chuỗi. Số token chỉ tính nội dung các kết quả, chưa tính lời gọi, vỏ giao thức, lịch sử, cache hay nén.
- Lượt đầu các tệp mất 172–344 ms, lượt lặp 15–32 ms. Đây là quan sát của một lần chạy, không phải phân vị hiệu năng.

Đã gọi trực tiếp sáu tình huống hook. Đọc rộng Python và JavaScript lớn nhận gợi ý. Tệp nhỏ và lệnh có khoảng dòng giữ nguyên. Antigravity chế độ mở rộng có gợi ý, chế độ nghiêm ngặt chỉ trả quyết định hợp lệ. Ba lần chạy qua chính `chimera-hook.exe` trong cấu hình Codex cho kết quả đúng ở cả ba trường hợp tệp lớn, vùng dòng và tệp nhỏ. Mất 25–29 ms, không thay đổi quyền đọc. Gợi ý chỉ tác động tới các lệnh đọc được ứng dụng chuyển cho hook.

## Kiểm toán đường gọi

[Bản quét r130](261224_NANO_PY_SCAN_V5_R130.json) bao gồm 398 module và 253 tệp kiểm thử Python trong phạm vi bộ quét. Toàn bộ 398 mã băm nguồn đã được đối chiếu. Không thiếu điểm vào, không lỗi phân tích. So với [v4](261224_NANO_PY_SCAN_V4_FINAL.json), 326 module giữ phân loại production, 60 trong 71 tệp từng xếp test_only đã có đường gọi tĩnh tới ứng dụng. Kết quả mới là 386 production, 11 test_only, một tệp chưa xác định. Việc nhận diện lệnh `-m`, đích nạp trễ và đường gọi qua các gói cũng góp phần thay đổi phân loại.

Trong nhóm 11 có sáu tệp được script sử dụng. Năm tệp còn lại là `py_nano_mutations.py`, `py_nano_oracle.py`, `oram_channel.py`, `oram_store.py` và `session_hook.py`. Hai công cụ Nano có lệnh chạy trong tài liệu, đường dẫn ORAM xuất hiện trong khâu đóng gói. Riêng `platform/mmcss.py` chưa có đường gọi tĩnh đã xác định. Cả 20 tệp trong `legacy`, gồm 19 alias và tệp khởi tạo, vẫn có đường gọi. Không xóa module theo thống kê tĩnh.

## Kiểm thử và cách chạy lại

Chạy 21 tệp Python liên quan tới Nano, MCP, hook, truy vấn nguồn và phát hành trên Windows. Python 3.11.7 trả mã 0, 402 đạt, 11 kiểm tra con đạt, bỏ qua một ca Linux symlink. Đã chạy `py_compile` và Ruff nhóm F trên các đường mã đã sửa. Hai ca tạo kho Git từng lỗi vì `mock.patch.dict` khôi phục toàn bộ môi trường Windows làm mất giá trị Git rỗng ở tiến trình con. Các kiểm thử giờ chỉ phủ lên biến cần đổi bằng `ChainMap`. Sau mỗi ca trong ba tệp sửa, tiến trình Git riêng vẫn đọc được biến rỗng, đạt 15/15. Không đổi cấu hình Git toàn cục.

```powershell
$tests = @(
    'tests/test_nano_tournament.py',
    'tests/test_mcp_catalog.py',
    'tests/test_nano_projection.py',
    'tests/test_source_service.py',
    'tests/test_source_views.py',
    'tests/test_source_facts.py',
    'tests/test_source_facts_mcp.py',
    'tests/test_source_queries.py',
    'tests/test_source_recall.py',
    'tests/test_source_trials.py',
    'tests/test_exocortex_hooks_wire.py',
    'tests/test_hook_zero_scan_accel.py',
    'tests/test_omega_spine_mcp_hooks.py',
    'tests/test_wave6_atomic_patch_and_8kb_antispill.py',
    'tests/test_wave3b_hook_hygiene_and_output_diet.py',
    'tests/test_omega_spine_release_conductor.py',
    'tests/test_release_identity.py',
    'tests/test_release_isolation.py',
    'tests/test_release_restart.py',
    'tests/test_release_rollout_hardening.py',
    'tests/test_crlf_noosphere_hooks_20261129.py'
)
$logger = 'E:\DEV\Chung\.ch-relay\local-relay\scripts\tool-log.mjs'
node $logger -- python -m pytest -q -rs --disable-warnings --tb=short @tests
```

Chi tiết lệnh đo và cách tắt từng tính năng có trong [hướng dẫn vận hành](../NANO_TOURNAMENT.md). Tquota có báo cáo cùng tên trong kho relay ở commit `d4c7653e`. Bộ đầy đủ ở đó đạt 4.912, bỏ qua 6, lỗi 0. Chưa chạy toàn bộ repository Python hoặc triển khai Linux.

## Forge và quyền riêng tư

[Kiểm tra tách vai](261224_NANO_ROLES_V5_FINAL.json) dùng đúng một hàm thuần `extractLastPromptText` trong `optimizer.js`. Đã đối chiếu 256 ca thường, 64 ca giữ kín và 16 ca biên. Mã gốc khớp 336/336, bắt 29/29 đột biến. Ba phiên vai trò giới hạn chặn đủ 12 yêu cầu ngoài phạm vi. Danh mục Astra khả dụng, pool Antigravity báo 409 và lỗi xác thực token 400. Không chọn mô hình thay thế, không gửi yêu cầu sinh ứng viên. Cần người vận hành đăng nhập lại Antigravity và xác minh đúng Neon trước khi sử dụng lượt duy nhất đã cho phép.
