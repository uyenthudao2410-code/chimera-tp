# CHIMERA-TP 18.0.0 — kiểm tra và sửa đường làm việc của coding agent

**Ngày 15/12/2026 · Windows · Mức thử nghiệm cục bộ · Chưa triển khai**

Hai cải thiện rõ nhất là tra cứu Akashic ngay cả khi chỉ truyền repo và giữ Roslyn sẵn sàng khi có hoạt động C# giữa hai lượt xác minh. Bản sửa qua 883 bài kiểm thử và 12 kiểm thử con. Hai bài kiểm tra liên kết tượng trưng bị Windows từ chối quyền tạo liên kết.

Mình đề nghị giữ bản này ở mức thử nghiệm. Lần đo sau khi worker thật sự tắt chưa cho thấy cải thiện đáng kể. X-Ray vẫn trượt mục tiêu 5 ms cho một giao dịch đầy đủ. Chưa có bằng chứng để thay số liệu nghiệm thu chính thức của 62e hoặc kết luận đạt 5/5.

## 1. Mốc so sánh và vật phẩm

Mã gốc Git là `576768ca4a484c370c23673ace51b46a83ab3c97`. Cả hai beacon đang báo `infra_verified_catalog_20261215_v62e`. Phiên bản thư viện là `18.0.0`. SHA-256 của `RELEASE_MANIFEST.json` ở máy Windows là `d9be6d92612168e55fd1c8ea5e19dbb2f2af248eec814c0ad63592f75309eb5f`.

Gói cục bộ `tasks/CHIMERA_62E_AGENT_REVIEW_2026-12-15.zip` gồm các phần sau.

- `changes.patch` chứa 18 tệp khác Git gốc do phiên này sửa. `manifest.json` ghi SHA-256 từng tệp và SHA-256 cũ của 11 tệp thư viện trên máy Windows.
- `overlay/` chứa 11 tệp thư viện để đối chiếu với 62e. Mình đã tạo bản sao tách riêng trong thư mục tạm, kiểm 371 tệp ngoài cache, chỉ có đúng 11 tệp khác bản chạy. Không chép trực tiếp vào thư mục release đang hoạt động.
- `git-build/` là bản wheel thử nghiệm Windows x64 lấy từ Git gốc cộng thay đổi phiên này và DLL lõi giống hệt bản chạy. SHA-256 của wheel là `43a464dbb4754e46e02fc3b569ff0fbeb7fa032b07e0001f467ebc979f1fbe70`. Giữ nguyên số phiên bản. Gói này dùng để kiểm tra đóng gói, thiếu phần tùy biến riêng của release như `platform/omega_tail_ops.py` và `_bin/chimera-rtc.exe`.
- `evidence/` chứa phép đo, kết quả kiểm thử, lệnh chính và tổng hợp. Không kèm cơ sở dữ liệu Akashic, khóa, nội dung capsule hay bản sao dữ liệu cá nhân.

### Vì sao không đưa Git về 0 tệp thay đổi

Trước khi sửa có 11 tệp đã theo dõi thay đổi, tổng cộng thêm 1.634 và bớt 66 dòng, cộng 6 tệp chưa theo dõi. Mình ghi SHA-256 của cả 17 tệp trước khi sửa và so lại sau khi kiểm thử. Không tệp nào bị thay đổi bởi phần bàn giao.

So nội dung Python khi đã thống nhất CRLF và LF, sáu tệp sửa từ trước trùng release là `apex_synergy.py`, `quota_shield.py`, `phantom_tunnel.py`, `aeon_dynamo.py`, `egress_membrane.py` và `pulse_bus.py`. Bốn tệp `hyper_desk.py`, `mycelium_mesh.py`, `remote_mobile_ui.py` và `substrate.py` còn khác. Bản chạy cũng khác Git ở `remote_control.py` và `rtc_bridge.py`. Xóa hoặc cất toàn bộ thay đổi vào stash có thể làm mất phần tương ứng với bản đang dùng trong thư mục làm việc. Tệp thứ 11 là `tests/test_phantom_wake_proxy.py`. Tệp này có dòng trắng thừa ở cuối từ trước, nên `git diff --check` toàn kho trả 2. Lệnh giới hạn trong 18 tệp vừa sửa trả 0.

## 2. Bootstrap và Akashic

### Cây thư mục

Lượt MCP thật đầu tiên mất 331,71 ms. Cache cũ chiếm 38/40 vị trí. Đã kiểm tra cả 19 thư mục theo tên, vị trí, loại tệp, liên kết và trạng thái Git. Chỉ có thư mục và bytecode, tổng kích thước tệp 356.836 byte. Đã chuyển nguyên trạng sang `E:\DEV\.chimera-tp-pyc-archive-576768ca-1797327365840`. Có thể khôi phục bằng cách chuyển lại từng thư mục nếu đích chưa tồn tại. Chưa xóa bản lưu.

Bản cũ sau khi chuyển cache vẫn chỉ hiện 2/4 thư mục chính. Bản sửa liệt kê gốc trước, loại tên `.chimera-pyc-*` ngay lúc quét và hiện đủ `chimera_tp/`, `docs/`, `scripts/`, `tests/`. Bộ quét mã nguồn cũng bỏ qua các cây cache này.

- Trước khi chuyển, trung vị 8 lượt ở tiến trình riêng là 219,86 ms. Trong một lượt đo chi tiết mất 245 ms, bước Git chiếm 187 ms.
- Sau khi chuyển, cùng repo và bản sao DB, 16 lượt mỗi bên, trung vị bootstrap đầy đủ của 62e là 125,29 ms, bản sửa là 136,50 ms. P95 lần lượt là 476,67 và 347,82 ms. Với 16 mẫu, P95 theo cách lấy hạng gần trên là mẫu lớn nhất. Bản đầy đủ có thêm tra cứu Akashic và **chưa đạt 25 ms**.
- Chế độ nhanh mới đo 40 lượt, trung vị 0,538 ms và P95 0,694 ms trong tiến trình. Trạng thái Git bẩn, số lượng và danh sách thay đổi được để trống với `status_checked=false`. Nó hoãn Git status, lease, bộ nhớ, primer và quota. Không so trực tiếp chế độ này với lượt qua HTTP đầy đủ.

### Bộ nhớ dùng chung

Mã cũ đã chuẩn hóa đường dẫn Windows ở một số điểm và đã có migration. Truy vấn chỉ có repo không cung cấp danh sách băm cho capsule. Truy vấn antibody lại dùng tên thư mục như từ khóa lỗi. Cả hai có thể trả 0 dù DB có dữ liệu.

Với cùng ảnh chụp SQLite trước migration, truy vấn chỉ theo repo trả **0 → 4 capsule** và **0 → 2 hướng dẫn sửa lỗi**. Bootstrap đầy đủ trả 3 và 2. Đây là số kết quả đã lọc trong cửa sổ gần nhất. Bản sửa xét tối đa 24 đường dẫn ứng viên, xác minh tối đa 12 tệp và 2 MiB, từ chối đường dẫn bên ngoài, chỉ trả capsule có SHA-256 khớp. Khi truyền danh sách rỗng tường minh, kết quả vẫn rỗng. Duyệt antibody không tăng bộ đếm hit. Gợi ý chỉ nói đọc tệp được loại khỏi kết quả và bộ học lỗi.

Bản sao được tạo bằng SQLite backup khi daemon còn hoạt động. Trên bản sao ngoại tuyến đã chạy migration thực, rồi chạy lại ở chế độ kiểm kê. Riêng repo có 4 dạng khóa về 1, số capsule từ 396 xuống 369. Toàn kho từ 3.099 xuống 2.949, gộp 150 bản trùng. Cả 340 antibody vẫn có trong DB, 77 mục đang hoạt động bị cho hết hạn. Riêng repo có 23/35 mục tín hiệu thấp theo tiêu chí mới, trong đó 2 mục chưa hết hạn. Trước đó bộ lọc cũ đánh dấu 19/35. Hai bản đều trả `PRAGMA integrity_check = ok`. Kiểm tra lại cho 0 khóa cần chuẩn hóa, 0 bản cần gộp và 0 mục mới cần cách ly. **Chưa migration DB thật.**

## 3. X-Ray

### Độ trễ và độ đúng

P95 là giá trị ở hạng làm tròn lên của 95% số mẫu đã sắp tăng dần. Các phép gộp dưới đây tính trực tiếp từ từng giao dịch, không lấy trung bình của các phân vị.

Phép chính dùng HTTP nội bộ trên cổng trống riêng của từng tiến trình, gọi `measure_source_rewrites.exercise` với đối tượng Live trỏ đến cổng thử và kiểm tra PID của daemon. Mỗi giao dịch gồm một `surgical_bundle` và một batch 4 thao tác. Mỗi lượt có 150 tệp, 250 lần ghi tại chỗ, 250 lần thay tệp và 20 lần sửa qua liên kết cứng tạo bên ngoài rồi bỏ liên kết. Mỗi lần đều giữ nguyên kích thước và thời gian sửa. So sánh 5 kết quả gồm ký hiệu, lát cắt, cấu trúc, tìm kiếm và SHA-256 với giá trị vừa ghi.

- **Cùng nền release, có bytecode ở cả hai bên**. Hai cặp đảo thứ tự, 1.040 giao dịch mỗi bên, tệp `baseline9–10` và `matched9–10`. Trung vị **16,663 → 12,000 ms**, giảm 28,0%. P95 **19,714 → 17,472 ms**, giảm 11,4%. Tối đa 25,833 → 22,626 ms. Đỉnh working set của tiến trình thử 47,66 → 47,40 MiB. Bản thử đã chạy `compileall --invalidation-mode checked-hash` trong thư mục tạm. Mỗi bên có 367 tệp bytecode.
- **Cùng nền release, bản sửa chưa biên dịch trước**. Bốn cặp, 2.080 giao dịch mỗi bên, tệp `baseline5–8` và `matched5–8`. Trung vị 17,387 → 13,029 ms. P95 21,545 → 19,247 ms. Tối đa **40,407 → 60,455 ms**. P95 của riêng hai cặp đầu tăng từ 20,968 lên 21,492 ms. Đỉnh working set 47,57 → 68,54 MiB. Biên dịch trước là một khác biệt quan trọng khi so RAM. Số liệu chưa đủ để quy hết biến động cho một nguyên nhân.
- **Hai phép phụ**. So với cây làm việc ở giai đoạn đầu, P95 19,071 → 14,017 ms. So với wheel tách từ Git, P95 22,401 → 17,180 ms, tối đa 36,371 → 54,147 ms. Mỗi phép có 1.040 giao dịch mỗi bên. Cả hai mang thêm khác biệt về mã nền nên mình dùng hai phép cùng nền ở trên để kết luận.
- **Lát cắt đơn lẻ có phiên**. Đọc dòng 60–110 của `streamable_mcp.py`, 60 lần mỗi bên, không yêu cầu trailer. Trung vị 4,433 → 2,127 ms, P95 6,653 → 2,980 ms. Đây là thời gian gọi trong tiến trình.

Cả 10.400 giao dịch HTTP hoàn chỉnh đều đạt cả 5 kiểm tra. Một lần chạy đối chứng .NET và một lượt X-Ray đang chạy đồng thời đã kết thúc với mã 1, không đủ dữ liệu và không có thông báo giải thích nguyên nhân. Đã chạy lại tuần tự cho đủ mẫu. Không tính lượt dở dang là đạt. Số 39,09 ms trước đây nằm trong một đợt vận hành khác, không dùng làm mẫu đối chứng ở đây.

### Cơ chế thay đổi

Trong cùng một lượt chứng minh đầu vào, các thao tác trên cùng tệp dùng chung kết quả phân giải đường dẫn. Lần kiểm tra sau khi đọc vẫn bắt đầu mới. Khi danh sách tên tệp và thứ tự giống nhau, có thể dùng lại đối tượng đường dẫn và phân loại tệp test. Nội dung, mã băm và phiên bản vẫn được cập nhật. Lát cắt nhỏ dùng dữ liệu nhị phân một lần cho băm và hiển thị. Tệp lớn hoặc quá nhiều dòng quay về đọc tuần tự. `include_psychic_trailer=false` có hiệu lực cả khi chỉ hỏi một tệp.

Chưa dùng USN/inotify làm chứng cứ duy nhất. Bài kiểm tra liên kết cứng minh họa một đường sửa ngoài thư mục mà thông báo riêng của thư mục có thể bỏ sót. Chưa đạt P95 dưới 5 ms cho giao dịch đầy đủ. Chưa có dữ liệu để hứa truy vấn mọi kích thước repo trong thời gian cố định.

## 4. Roslyn và .NET

Máy có .NET SDK 10.0.102. Dùng fixture 4 dự án Core, Api, Direct.Tests, Indirect.Tests. Mỗi lượt thay đổi giữ nguyên kích thước và timestamp. Hai ca cố ý sai phải ra kết quả test đỏ, các ca còn lại phải xanh. Đối chiếu số test đỗ theo suite và không lấy kết quả test từ cache.

- **Có hoạt động C# giữa hai lượt**. Nghỉ 50 giây sau lượt đầu, đọc `Api/Service.cs` ở giây 20. Lượt đầu 62e → cây làm việc là **3.412 → 910 ms**. Lượt đảo thứ tự dùng wheel rồi đối chứng 62e, viết theo chiều trước → sau là **2.867 → 1.033 ms**. Lượt thứ hai có JSON kiểm tra hash đầu vào và kết quả của cả 5 bước. Worker bản cũ đã thoát ở giây 50. Worker bản sửa còn sống và dùng lại SDK đã kiểm chứng. Tiến trình con giữ khoảng 129–130 MiB riêng. Các worker của lượt đo hoàn chỉnh đã thoát khi đóng phiên.
- **Worker đã tắt thật sự**. Chạy `measure_retired_scope.py` với 2 cặp đảo thứ tự, thời gian nghỉ để thu hồi 0,65 giây. Cả hai bên 8/8 lần sửa dưới 5 giây. Trung vị 3.286 → 3.242 ms, tối đa 3.735 → 3.686 ms. Không có worker nào được tái sử dụng. Chênh lệch trung vị khoảng 1,4%, chưa chứng minh đã xử lý triệt để khởi động lạnh. Lần khởi động đầu của một lượt bản thử vẫn mất 5.010 ms.
- **Thay đổi chính sách**. Đặt `CHIMERA_DOTNET_ACTIVITY_LEASE=1` trong tiến trình thử để gia hạn worker đã xác minh khi đọc hoặc sửa C# thành công trong đúng workspace. Giữ giới hạn nghỉ 45 giây và chặn gia hạn quá 300 giây kể từ lần xác minh thật. Nếu mức dùng RAM máy ≥ 90% hoặc mất số đo, không gia hạn. Kiểm tra lại ở nhịp thu hồi. Đọc tệp không tự khởi chạy compiler. Mặc định chính sách này tắt.
- **Tương thích SDK**. Duy trì dấu vân tay bản 10.0.102 đã đo. Cho phép cấu hình thêm bản vá 10.0 qua `CHIMERA_DOTNET_STARTUP_PINS`, JSON theo phiên bản với `pack`, `compiler`, `reference`, `assembly`. Ba trường cuối là SHA-256 đã xác nhận độc lập. Sai cấu hình hoặc không khớp đi qua luồng chuẩn. Đã thử bằng fixture thay phiên bản và sửa byte. Chưa chạy SDK 10.0.103 thật và chưa mở khóa các adapter chuyên biệt cho SDK khác.

Đoạn `lease.previous` trong startup không giải thích mọi lần khôi phục chậm. Khi có biên nhận hợp lệ và một dự án thay đổi, luồng build có thể vào replay trước bước khởi động song song. Phiên này không đưa máy chủ Roslyn mới vào daemon và không móc dữ liệu SSE của mô hình.

## 5. Thao tác cho agent và kiểm soát thử nghiệm

Catalog vẫn có 6 công cụ, qua kiểm thử SHA-256 và độ dài của schema. Các thao tác mới đi qua trường `ops` và `edits` có sẵn. Ví dụ sau áp dụng với bản sửa trong phòng thử nghiệm.

```json
{
  "repo": "E:/DEV/chimera-tp",
  "include_psychic_trailer": false,
  "ops": [
    {"op": "quick_bootstrap"},
    {"op": "file_slice", "path": "chimera_tp/__init__.py", "start_line": 7, "end_line": 10, "anchors": true},
    {"op": "git_log", "limit": 3},
    {"op": "git_diff_stat", "staged": false, "limit": 5},
    {"op": "json_query", "path": "docs/reports/CHIMERA_VERIFIED_SCOPE_2026-12-15.json", "query": "keys"}
  ]
}
```

- **Sửa bằng neo**. Dòng trả về dạng `7#hh|nội dung`. Lấy nguyên nhãn thực của dòng đầu và cuối làm `anchor_start`, `anchor_end`, kèm `path`, `new` và `base_sha256` từ cùng lát cắt. Nhãn ngắn có thể trùng. SHA-256 toàn tệp bắt buộc để bắt cả sửa đổi giữa hai đầu. Có kiểm tra lại sau bước xác minh trước khi ghi, kiểm tra chồng lấn, từ chối trộn cách sửa cùng tệp và bảo toàn CR/LF/CRLF. Không bảo đảm khóa độc quyền trước tiến trình ngoài ghi đúng vào khe giữa kiểm tra và thay tệp. Không tự đoán vị trí bằng AST khi neo đã sai. Chưa đo mức giảm retry trong sử dụng thật.
- **Dữ liệu có cấu trúc**. `sqlite_ro` nhận `params` dạng danh sách hoặc object cho biến ràng buộc, tối đa 128 giá trị, vẫn giới hạn DB trong repo. `json_query` đã tồn tại. Đã sửa trường hợp cắt `compact` nhưng vẫn trả toàn bộ `value`. Khi cắt, `value=null` và `truncated=true`. Giới hạn đầu vào 8 MiB. Đã đọc được khóa của báo cáo thật 3.780.562 byte. Hai thao tác Git dùng đối số cố định và tối đa 50 hàng. `git_diff_stat` tách staged và unstaged, không tính tệp chưa theo dõi.
- **Dừng thử nghiệm kém hiệu quả**. Trong `chimera_hive_cortex` với `action=agent_cycle`, `goal=trial`, có thể truyền thêm chuỗi JSON `content` tối đa 1.024 byte như `{"max_files":2,"rss_mib":80,"min_gain_pct":5}`. Kiểm soát số tệp đã khai báo, đỉnh RSS của tiến trình điều phối tại các điểm kiểm tra và mức tăng tốc so với trung bình hai đối chứng cùng vòng. Dừng riêng ứng viên trượt ba vòng liên tiếp. Không thay đổi oracle, holdout hay quyền triển khai. Thử giới hạn bằng số đo mô phỏng và chạy bộ kiểm thử trial hiện có. Chưa có bằng chứng về tiết kiệm token hoặc hiệu năng hai agent ngoài thực tế.

## 6. Trạng thái hai máy và các cổng nghiệm thu

Lệnh `python -B -X utf8 scripts/chimera_evolution_audit.py --live --repo .` trả 0 lúc 16 giờ 52 theo giờ Việt Nam. Cả hai beacon trả HTTP 200. Đây là quan sát của release cũ đang chạy. Không dùng để chứng minh hiệu quả của bản sửa.

- Windows có RSS 32,42 MiB, đỉnh 70,05 MiB, 4 cartridge có bằng chứng còn hiệu lực, 12 cartridge có đúng 0 mẫu. Số mục có bằng chứng từng là 3 rồi 5 ở các thời điểm khác. Cửa sổ xác minh thay đổi theo lưu lượng.
- svhome có RSS 57,37 MiB, đỉnh 60,53 MiB, 1 cartridge có bằng chứng còn hiệu lực và 13 cartridge có đúng 0 mẫu. Chưa đo lại 9 giờ, chưa đo đỉnh cgroup mới.
- Thống kê egress tại thời điểm trên cho thấy 35/35 yêu cầu ở Windows và 1.277/1.277 ở svhome là CONNECT. Cả hai có 0 yêu cầu L7. Vì mẫu số bằng 0, trường tỷ lệ hit L7 mới trả `null`. Không thể kết luận cache xử lý sai từ chỉ số 0 hit. IronCage của daemon thật vẫn báo 0 hit trên 2.132 miss tại lần đọc sau. Chưa có căn cứ đổi TTL toàn hệ thống.
- Kiểm kê toàn máy đọc được 500 bản ghi hành trình trong 1 tệp. Khi lọc theo repo, cả 500 bị loại vì không xác nhận được đúng repo. Giao diện MCP `rem_audit` trước đó không truyền tệp đầu vào. Không dùng các bản ghi không xác định để tự động học.
- Có thể lưu mốc bằng `--json-out` và đối chiếu bằng `--previous-live`. Sau ít nhất 30 ngày, hai mốc cùng máy có cùng cartridge 0 mẫu sẽ đưa tên vào danh sách cần rà soát. Hai ảnh chụp không chứng minh vắng lưu lượng trong suốt khoảng giữa. Chưa tự tách gói, xóa cartridge hoặc loại 65 script `measure_*.py` vì các bộ xác minh lịch sử còn đối chiếu cả mã băm script. Không thêm script đo mới trong repo. Trần 80 MiB của học thuyết áp dụng cho bộ nhớ daemon. Mục tiêu 80 tệp trong tài liệu đầu vào là một đề xuất riêng.

### Kết quả xác minh

Đã chạy `python -B -X utf8 scripts/verify_scope_report.py`, mã 0. Với `--require-targets` mã thực là 2. Báo cáo lưu vẫn 2/5. Hai mục đạt là RSS Linux trong 50 phút và mọi lượt sửa trực tiếp dưới 5 giây. Ba mục trượt là P95 sửa dưới 3 giây, khôi phục dưới 5 giây và các lượt thu hồi tăng tốc dưới 5 giây. Trong 32 lượt sửa foreground, P95 gộp là 2,964 giây. Nhánh agent riêng là 3,288 giây. Bộ xác minh còn xét đợt 62e ban đầu với P95 4,272 giây. Đỉnh khôi phục 8,115 giây vẫn nằm trong bằng chứng lịch sử. Không thay đổi dữ liệu hoặc nới ngưỡng kiểm.

Lệnh kiểm thử gồm 27 tệp trong `evidence/commands.txt`, mã 0. Phiên chạy có `GIT_CONFIG_COUNT=0` riêng cho tiến trình thử để tránh mất giá trị rỗng khi khởi tạo repo tạm qua trình ghi log. Không thay cấu hình Git máy. Hai ca bỏ qua nằm ở `test_dotnet_adapter.py` và `test_rem_dreamer_and_causal_delta.py`. Bộ kiểm thử đã bắt hai lỗi của bản nháp về CR và cache batch có đường dẫn bị từ chối. Đã sửa và chạy lại. Chưa chạy toàn bộ kiểm thử ngoài 27 tệp này.

Build trong thư mục tạm bằng `python -B -X utf8 -m pip wheel . --no-deps --disable-pip-version-check --retries 1 --timeout 15 --wheel-dir ../wheel`, mã 0. Thử lần đầu không cách ly thất bại do setuptools 65.5.0 và thiếu wheel. Lượt hoàn tất dùng môi trường build cách ly. Đã kiểm CRC 376 mục bên trong, so mã 11 tệp và DLL, giải nén vào thư mục tạm và gọi bootstrap bằng bản đã đóng gói.

### Tệp đã sửa

- Đường đọc, ghi và bộ nhớ trong `chimera_tp/omega_spine/` gồm `streamable_mcp.py`, `akashic_cortex.py`, `csharp_xray.py`, `source_revisions.py`, `hyper_retrieval.py` và `agent_trials.py`.
- .NET trong cùng thư mục gồm `dotnet_build.py`, `dotnet_compiler.py` và `dotnet_startup.py`.
- Truy vấn và kiểm kê gồm `chimera_tp/platform/agent_probe.py`, `chimera_tp/platform/rem_dreamer.py` và `scripts/chimera_evolution_audit.py`.
- Trong `tests/` đã cập nhật `test_agent_cycle.py`, `test_akashic_detox_synapse.py`, `test_dotnet_idle.py`, `test_dotnet_startup.py`, `test_rem_dreamer_and_causal_delta.py` và `test_source_queries.py`.

**Quyết định vận hành.** Giữ nguyên daemon của cả hai máy. Muốn chuyển sang chạy thật cần đóng gói lại từ nguồn đã hòa giải các khác biệt release, xác nhận nâng cấp và cửa sổ dừng writer nếu muốn hợp nhất DB. Cần thử lại trên máy đích trước khi thăng hạng, nhất là cold start, đỉnh RAM và độ trễ đuôi. Chưa commit, push, xuất bản, triển khai hay thay đổi thiết lập dịch vụ.
