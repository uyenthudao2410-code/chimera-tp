# Chimera v46j · Kết quả nâng cấp hạ tầng coding agent

Ngày 14/12/2026 · Windows và svhome · Gói Python `18.0.0`

**Giữ v46j trên cả hai máy.** Trên svhome, cả 301 mẫu RSS đều dưới 60 MiB. Trung vị giảm từ **65,520 xuống 55,223 MiB**. Chuỗi tám lần sửa nhanh hơn **56,03% trên Windows** và **41,68% trên Linux**. Bài kiểm tra dependency qua API trực tiếp tăng từ 5/15 lên **15/15** kết quả đúng. Qua `agent_cycle`, bản mới cũng đạt 15/15.

Cải tiến quan trọng nhất về độ tin cậy là chặn kết quả đạt sai. Cùng một tệp, cùng kích thước, cùng thời điểm sửa, bản cũ có thể bỏ sót lỗi ở thư viện mà dự án kiểm thử dùng gián tiếp. Bản mới đi ngược theo quan hệ phụ thuộc rồi chạy đúng bộ test. Đổi lại, bài C# trên Windows tốn thêm khoảng 11,3 giây mỗi lượt trực tiếp. Cần tính chi phí này khi lập kế hoạch công việc.

[JSON chứa số đo và kết quả từng lượt](CHIMERA_POLYGLOT_WORKER_2026-12-14.json) · [Công cụ đối chiếu độc lập](../../scripts/verify_polyglot_report.py) · [Báo cáo v45c](CHIMERA_AGENT_CYCLE_2026-12-14.md)

## Phạm vi và cách đo

Bản đối chứng là [v45c](https://github.com/uyenthudao2410-code/chimera-tp/commit/638b9f151f0c6ebb52c0955f4a0bbf593b512cf6). Bản mới gồm [worker và đồ thị dependency](https://github.com/uyenthudao2410-code/chimera-tp/commit/4a26286d4fe0f97ebe27fe327c395c99b59fa097) cùng [các sửa đổi kết thúc ở v46j](https://github.com/uyenthudao2410-code/chimera-tp/commit/1a026332837bbbeaf030c9adaa6055fa176f279d). Hai checkout dùng nhánh `codex/workstation-integration-20261127`. Runtime khởi chạy từ thư mục release bất biến. Mỗi máy có bộ tệp native riêng.

- Windows dùng Python 3.11.7, SQLite 3.43.1, Node 24.19.0 và .NET SDK 10.0.102.
- svhome dùng Python 3.14.4, SQLite 3.46.1 và Node 24.22.2. Máy này không cài SDK .NET.
- Cả hai dùng pytest 9.1.1 cho các nhóm hồi quy. Các phép đo workflow Python dùng `unittest` trong môi trường tách biệt. Phép thử C# dùng xUnit 2.9.3, Microsoft.NET.Test.Sdk 17.14.1 và xunit.runner.visualstudio 3.1.4 trên net10.0.

Với mỗi tác vụ, mình chạy bảy cặp trên Windows và năm cặp trên Linux, đổi thứ tự A/B sau mỗi cặp, tổng cộng 120 lần đo trên năm tác vụ. Mỗi lượt mở tiến trình Python mới và kiểm tra đường dẫn gói đã import. Bốn tác vụ xử lý mã cùng đọc `streamable_mcp.py` của v45c, SHA-256 sau chuẩn hóa xuống dòng là `7c6d2d4f12f7aa9251b96e7bc0fbbd76baab59d8cbd2f6cd876b3a80e2dad813`. Workflow tạo repo thử riêng. Thời gian bên dưới là trung vị. Phần trăm tính trên hai trung vị, số cặp thắng tính riêng. P95 lấy mẫu ở vị trí làm tròn lên của 95% số quan sát. Với năm hoặc bảy cặp, P95 trong mỗi nhóm trùng giá trị lớn nhất.

## Chi phí khởi động và sửa mã

Worker biên dịch Python chỉ dùng `compile`, không chạy mã dự án. Đầu vào nhỏ đến 24 KiB được xử lý ngay. Với tệp lớn, worker chạy tách biệt bằng `-I -S -B -u`, kiểm tra PID và số thứ tự phản hồi. Sau ba giây rảnh, 16 yêu cầu hoặc khi RSS worker đạt 64 MiB, tiến trình được thu hồi. Deadline mỗi yêu cầu là 45 giây. Worker gắn với phiên tài nguyên trên Linux. Khi chuyển sang kiểm tra hợp đồng, Chimera thu hồi trình biên dịch đang rảnh trước để tránh hai tiến trình lớn chồng lên nhau.

**Windows.** Lần kiểm tra cú pháp đơn giảm 184,200 → 139,143 ms, nhanh hơn 24,46%. Chuỗi tám lần sửa giảm 1.541,469 → 677,854 ms. Lượt đầu trong chuỗi giảm 198,640 → 139,659 ms, các lượt kế tiếp giảm 189,124 → 74,997 ms. CPU của worker trong chuỗi giảm 1.296,87 → 593,75 ms. Kiểm tra hợp đồng giảm 1.633,830 → 1.180,285 ms. Patch thử với hợp đồng nghiêm ngặt giảm 1.761,714 → 1.346,422 ms. Cả bốn tác vụ đều nhanh hơn trong 7/7 cặp.

**svhome.** Cú pháp đơn giảm 336,617 → 273,467 ms, nhanh hơn 18,76%. Chuỗi tám lần sửa giảm 2.772,864 → 1.617,181 ms. Lượt đầu giảm 367,357 → 271,601 ms, các lượt tiếp theo giảm 335,710 → 190,371 ms. CPU của worker trong chuỗi giảm 1.543,80 → 934,77 ms. Kiểm tra hợp đồng giảm 2.624,313 → 2.096,853 ms. Patch thử giảm 3.048,479 → 2.210,261 ms. Cả bốn tác vụ đều nhanh hơn trong 5/5 cặp.

Trong cả 12 chuỗi v46j, một PID biên dịch xử lý hết tám lần sửa, gồm hai lần chèn `return` sai ở cấp module. Tất cả 96 phán quyết đều đúng. Bản đối chứng không ghi PID. Số liệu về chi phí tiến trình trong JSON tách `startup_ms` của constructor, `ms` của tác vụ, `process_ms` từ lúc mở đến khi thu tiến trình, `worker_cpu_ms` do worker báo và `child_cpu_sample_ms` lấy mẫu 5 ms một lần. Không dùng thời gian constructor để suy ra toàn bộ thời gian mở worker.

Phép đo patch chỉ chạy `dry_run`. Trung vị đỉnh RSS lấy mẫu của toàn cây tiến trình patch giảm 102,79 → 97,87 MiB trên Windows và 102,57 → 96,19 MiB trên Linux. Đỉnh riêng của worker hợp đồng tăng nhẹ 62,29 → 62,30 MiB và 60,60 → 60,78 MiB. Việc tối ưu tập trung vào thời gian CPU và tránh giữ đồng thời hai worker lớn.

## Hiệu quả ở cấp phiên của coding agent

Trong bài ba lượt, `agent_cycle` chọn đúng `tests/test_z.py` dù có bảy bài nhiễu. Cả hai bản dùng ba lời gọi và gửi bốn đoạn mã. Ba lần chạy `unittest` độc lập xác định kết quả chuẩn trước từng lượt. Bởi vậy các số sau trả lời ba câu hỏi khác nhau.

- Từ lúc mở tiến trình đến khi kết thúc, Windows giảm 1.587,713 → 1.357,957 ms (14,47%), Linux giảm 2.717,851 → 2.413,549 ms (11,20%). Cả 12 cặp đều nhanh hơn.
- Bỏ thời gian mở tiến trình nhưng vẫn giữ ba lần chạy đối chứng, Windows giảm 1.194,682 → 1.164,732 ms, Linux tăng 2.047,309 → 2.097,766 ms (2,46%).
- Chỉ cộng ba lượt agent, Windows giảm 385,889 → 369,234 ms (3/7 cặp nhanh hơn). Linux tăng 346,568 → 349,789 ms (2/5 cặp nhanh hơn). Số mẫu ít và chênh lệch nhỏ. Lượt lặp đơn trên Linux tăng từ 3,637 lên 4,316 ms dù 3/5 cặp nhanh hơn.

Mình kiểm tra thêm 24 phiên riêng, mỗi phiên có một lần thấy lỗi, một lần sửa, 32 lần dùng lại kết quả và một lần tái tạo lỗi bằng nội dung mới. Tổng cộng **840 lượt**. Mọi lần thay đổi đều giữ nguyên kích thước và thời điểm sửa. Mỗi lần dùng lại phải có `cache_hit`, không đọc lại ngữ cảnh và không gửi đoạn mã. Mỗi lần sửa hay tái tạo lỗi phải chạy lại test.

- Windows có 224 lần dùng lại mỗi bản. Trung vị giảm 10,2374 → 8,9112 ms, P95 giảm 13,7122 → 11,7141 ms. Sáu trong bảy cặp giảm trung vị. Tổng thời gian gọi agent mỗi phiên giảm 961,983 → 881,830 ms.
- Linux có 160 lần dùng lại mỗi bản. Trung vị giảm 3,0109 → 2,5495 ms, P95 giảm 4,4406 → 2,8905 ms. Cả năm cặp đều cải thiện. Tổng thời gian gọi agent mỗi phiên giảm 415,789 → 365,356 ms.

Sau khi chuyển một số dịch vụ sang khởi tạo theo nhu cầu, profile trên Python 3.11 Windows phát hiện `platform.node()` gọi thêm tiến trình để lấy phiên bản Windows. Trong một lần đo, constructor quota mất 19,063 ms, trong đó 18,975 ms nằm ở lời gọi này. Chuyển sang `socket.gethostname()` giữ nguyên ưu tiên tên cấu hình và đưa thời gian của lần đo kiểm tra về 0,152 ms. Bảy cặp riêng giữa v46b và v46j đo khởi tạo hook cộng xử lý yêu cầu đọc blob. Lần đầu giảm 169,046 → 1,520 ms, lần thứ hai trong cùng trình thông dịch giảm 124,082 → 1,158 ms. Mỗi lần dùng một runtime tạm mới. Không quy toàn bộ mức giảm đó cho tên máy.

## Kiểm chứng C#, JavaScript và TypeScript

Bộ chọn duyệt ngược từ tệp thay đổi đến các test sử dụng nó. Với C#, Chimera dựng đồ thị `ProjectReference`, tính cả tệp nguồn liên kết qua `Compile Include` và dự án tham chiếu bắc cầu. Với JS/TS, bộ chọn đọc đường dẫn tương đối, `index`, export lại, CommonJS, import động có chuỗi cố định, một số alias cấu hình và package nội bộ. Đồ thị có chu trình vẫn trả đường dẫn giải thích lựa chọn. Cấu hình hoặc import động chưa phân giải được sẽ mở rộng phạm vi test. Nếu vượt giới hạn, kết quả báo thiếu kiểm chứng. Một lần quét cho phép 16.000 mục thư mục, 2.048 tệp, 32 MiB nội dung, 4 MiB mỗi tệp và 32.000 cạnh. Agent mặc định chọn tối đa 12 test, trần 24.

Mỗi ca đi qua lỗi → sửa → tái tạo lỗi. Test Node thật nằm sau bảy bài nhiễu. Trong ca C#, dự án kiểm thử trực tiếp luôn đạt và dự án tham chiếu gián tiếp mới bắt được lỗi. Khi so sánh cả JS, TS và C# trên Windows cùng JS và TS trên Linux, API trực tiếp của v45c trả đúng 5/15, v46j đạt 15/15 và `agent_cycle` v46j cũng đạt 15/15. JSON ghi từng tập test, runner, số bài đạt và trạng thái dùng lại kết quả. Cả hai đường gọi của v46j đều chạy lại toolchain bên ngoài. Chỉ một mã thoát khác 0 chưa đủ để xác nhận bài thử phát hiện đúng lỗi.

**C#.** Trên Windows, v45c báo đạt cả ba lần, trung vị 1,844 giây. v46j build chung bằng `.slnx` khi SDK hỗ trợ, đọc TRX của từng dự án và ghi nhận lần lượt số bài đạt ở dự án trực tiếp và gián tiếp là (1,0), (1,1), (1,0). Trung vị 13,125 giây qua API trực tiếp và 12,719 giây qua agent. Thời gian này không gồm bước restore của fixture. Không chạy .NET trên Linux.

**Node.** Trong bài mở rộng, từng đuôi `.mjs`, `.mts`, `.js`, `.ts`, `.cjs` và `.cts` chạy ba lần qua hai API trên hai máy, đúng 72/72. Đây là lượt chạy bổ sung, có lặp lại hai định dạng của tập chính. Trên Windows, v45c trực tiếp đúng 6/18, v46f đúng 17/18. Trường hợp còn sót là mã TypeScript CommonJS hợp lệ mà `node --check` xử lý như JS thuần. Bản mới dùng `stripTypeScriptTypes` rồi kiểm tra cú pháp bằng `vm.compileFunction` hoặc `vm.SourceTextModule` theo định dạng module. Bước này không thực thi nguồn. Bộ test thật chạy riêng bằng `node --test`. Một test trống hoặc chỉ bị bỏ qua không được công nhận.

**Lỗi phát hiện sau v46i.** Khi hàm `require` nằm trong biểu thức nội suy của template literal, bộ đọc cũ bỏ qua phần mã đó. Nếu một bài trực tiếp đã khớp, bài gián tiếp không được chọn. Mình đối chiếu với Node chạy đầy đủ hai bài. Sau đó thử bốn cặp mỗi máy, xen kẽ gọi trực tiếp và qua agent. Trên 24 lượt nội suy của mỗi bản, v46i chỉ trả đúng trạng thái 8/24 và chưa lần nào chọn đủ hai bộ test. v46j chọn đủ và trả đúng 24/24. Bộ đọc mới theo dõi dấu ngoặc của biểu thức lồng nhau, bỏ qua chữ trong phần văn bản và giới hạn độ sâu ở 128.

Bài tốc độ dùng một fixture khác có cùng hai bộ test thực ở cả v46i và v46j. Bảy tệp JS phụ sẽ ném lỗi nếu bị thực thi trong giai đoạn kiểm tra cú pháp. Với tám tệp thay đổi, v46j dùng một tiến trình kiểm tra cú pháp, từng tệp có phạm vi riêng, hai bộ test chạy tách biệt. Trên 12 quan sát mỗi bản mỗi máy, trung vị Windows giảm 843,5 → 406,0 ms (51,87%) và Linux giảm 702,231 → 410,610 ms (41,53%). Mọi kết quả kiểm tra đều đúng. Lô chỉ có một tệp JS thuần vẫn dùng `--check`.

Bộ phân tích tĩnh chưa thay thế trình biên dịch TypeScript hoặc bộ đánh giá đầy đủ của MSBuild. Bài đo xác nhận cú pháp và test thực thi được bằng Node của hai máy. Chưa chạy `tsc --noEmit`, chưa xác nhận thực thi JSX/TSX và chưa bao phủ mọi cơ chế module tùy biến. Khi snapshot không đầy đủ hoặc đầu vào đổi trong lúc chạy, Chimera trả trạng thái chưa xác minh hoặc yêu cầu thử lại. Về API Node, mình đối chiếu [module](https://nodejs.org/download/release/v24.19.0/docs/api/module.html), [hỗ trợ TypeScript](https://nodejs.org/download/release/v24.19.0/docs/api/typescript.html) và [VM](https://nodejs.org/download/release/v24.19.0/docs/api/vm.html) của v24.19.0, rồi kiểm chứng bằng hai phiên bản Node nêu trên.

## Đo RAM trực tiếp

Mỗi máy có 301 mẫu cách nhau ba giây trong khoảng 15 phút, sau khi đủ ứng dụng online. Mỗi mẫu kiểm tra beacon, sức khỏe, PID, epoch, danh sách công cụ và thống kê chỉ mục. Cứ năm mẫu lại tìm `chimera`, tổng cộng 61 truy vấn mỗi máy. RSS là dung lượng trang nhớ cư trú của tiến trình daemon. Đỉnh vòng đời lấy từ hệ điều hành để theo dõi cả đột biến nằm giữa hai lần lấy mẫu. RAM riêng ở đây là `RssAnon` trên Linux và Private Bytes trên Windows. Tổng RSS cả cây gồm tiến trình con, có thể đếm trùng trang chia sẻ. Các chỉ số dùng MiB, mỗi MiB bằng 1.048.576 byte.

Bản đối chứng v45c chỉ có 41 mẫu trong hai phút mỗi máy và ít tiêu chí hơn bản cuối. Đây là hai cửa sổ hoạt động khác nhau. Chênh lệch quan sát được phản ánh cả mã, cấu hình và tải thực. Không thể gán toàn bộ chênh lệch cho một thay đổi duy nhất.

**svhome.** Trung vị RSS 65,520 → 55,223 MiB, P95 65,793 → 56,289, lớn nhất 66,355 → 57,930. Số mẫu chạm hoặc vượt 60 MiB giảm từ 41/41 xuống 0/301. Đỉnh vòng đời 70,781 → 58,508 MiB, `RssAnon` lớn nhất 39,953 MiB, cả cây lớn nhất 57,930 MiB. Tất cả mẫu `VmSwap` bằng 0. Độ trễ beacon trung vị 5,068 ms, P95 6,269 ms. Số liệu này chỉ mô tả thời gian quan sát và tải đã thử.

**Windows.** Trung vị RSS 32,852 → 37,254 MiB, P95 44,738 → 44,992, lớn nhất 44,758 → 53,234. Đỉnh vòng đời 107,547 → 58,414 MiB. Private Bytes trung vị 65,700 → 57,332 MiB, lớn nhất 64,547 MiB. Cả cây lớn nhất 133,598 MiB. Độ trễ beacon trung vị 20,894 ms, P95 30,064 ms. Trần 80 MiB áp dụng cho daemon. Khi gọi build, test hoặc stream, máy vẫn phải cấp RAM cho tiến trình con.

Trong cửa sổ cuối, 602/602 lần kiểm tra sức khỏe đạt, cả hai máy luôn thấy ít nhất 2.818 tệp thuộc 26 repo và 122/122 lần tìm kiếm có kết quả. svhome có ít nhất sáu ứng dụng online và Windows ít nhất bốn. Hai node cùng công bố sáu công cụ MCP, JSON compact UTF-8 9.923 byte và JSON mặc định 10.676 byte. Trong hai đợt gây tải riêng qua HTTP trên Linux, 72 lần đọc đồ thị TypeScript sau khi sửa tệp khoảng 192 KB đều tìm được đường `math.mts → wrap.mts → math.test.mts`. Đây là thao tác `inspect`. Hai đường chạy kiểm thử thiếu phiên tài nguyên được xác nhận đều trả `guarded_build_required`.

### Các bản thử đã bị loại và nguyên nhân

- v46d, v46e, v46f và v46g lần lượt có RSS P95 trên Linux là 61,316, 60,371, 62,621 và 60,773 MiB. Dù trung vị có lúc dưới mục tiêu, v46f vẫn có 71/301 mẫu vượt hoặc chạm ngưỡng, v46g còn 25/301. v46i đạt trọn 301 mẫu dưới 60 MiB, P95 56,980 MiB, cao nhất 57,418 MiB. Mình đo lại toàn bộ v46j sau khi sửa lỗi nội suy.
- Windows v46f có RSS trung vị 33,379 MiB nhưng Private Bytes trung vị tới 418,300 MiB, đỉnh RSS vòng đời 171,734 MiB. Trong tiến trình thử, nạp NumPy làm Private Bytes tăng từ khoảng 15 lên 378 MiB và số luồng từ 4 lên 15. Bản mới so sánh trực tiếp các vùng BGRX, bỏ padding và không giải mã khung đứng yên. Không ép giảm working set, không thay đổi CPU, Turbo hay biến OpenBLAS toàn hệ thống.
- Trên khung tổng hợp 1920×1080 và 1365×767, bản cũ lấy mẫu cách hai pixel nên chỉ đúng 6/12 ca. Bản mới đúng 12/12 trong cả ba cặp. Với 1080p, trung vị của ba trung vị giảm 0,865 → 0,661 ms khi đứng yên và 0,806 → 0,082 ms khi thay toàn khung. Riêng ca chỉ đổi pixel cuối tăng 0,862 → 2,353 ms. Bản cũ bỏ sót pixel này. Đây là benchmark bộ so sánh, chưa phải phép đo độ trễ hiển thị đầu cuối.
- Trên Python 3.14, tạo opener HTTP trực tiếp có thể khởi tạo cả ngữ cảnh TLS chuẩn khi chưa dùng HTTPS. Ở hai lượt thử riêng, mỗi lượt 12 GET HTTP nội bộ và tạm dừng GC trong tiến trình thử, v46g tăng 10,059 và 7,871 MiB với 12 ngữ cảnh TLS. Bản v46h trì hoãn đến lúc dùng HTTPS chỉ tăng 0,016 và 0,004 MiB, không tạo ngữ cảnh TLS cho GET thuần. HTTPS và chuyển hướng giữ handler chuẩn. Fixture dùng handler thay thế để quan sát lời gọi. Dịch vụ thực vẫn dùng GC bình thường.
- Giao diện remote chỉ giữ một trang gzip, phân biệt cấu hình và thứ tự peer. Khi so hai cặp 15 yêu cầu trên Linux, HTML sau giải nén giống nhau ở 322.128 byte. Trung vị lab giảm từ khoảng 12,7 xuống 3,1 ms. Với cấu hình live v46j, trang Linux là 322.393 byte và trung vị 15 lần lấy lại ở hai đợt là 1,43 và 1,46 ms. Đã kiểm cả identity, gzip, manifest, SVG và PNG.

### Trạng thái giữ trong RAM và chỉ mục

Mình giới hạn lịch sử lỗi chưa ghép ở 128 cuộc trò chuyện với thời hạn năm bước, thay lệnh dài bằng dấu vân tay và giới hạn nhãn. Chạy 10.000 cuộc trò chuyện chỉ thành công rồi 600 lỗi có nội dung dài, dung lượng cấp phát còn giữ do `tracemalloc` ghi nhận giảm từ 11.163.954 xuống 800 byte sau phần đầu, từ 40.298.350 xuống khoảng 137–139 nghìn byte sau phần sau. Phép đo này chỉ tính cấp phát Python. Ở 512 phiên, mỗi cặp đo 11 đợt × 400 giao dịch, trung vị của ba trung vị cập nhật quota giảm 105,640 → 1,870 μs. Năm trường trả về được kiểm tra với kết quả đầy đủ.

Akashic chỉ mở SQLite khi cần thao tác SQL. Bản thử v46h đã đẩy chi phí mở DB sang lần gọi hook đầu. Một ca từ ngưỡng 5 ms lên 52,193 ms. Mình chuyển bước chuẩn bị DB về worker dự đoán có sẵn. Lần kiểm lại sau sửa cho năm lượt 1,911, 1,952, 1,503, 1,676 và 1,514 ms. Các nhóm hook được chạy tiếp trên release cuối.

Trên bản sao SQLite có 2.818 tệp và 26 repo, trước đây 160 lần đọc thống kê dẫn tới 160 truy vấn `GROUP BY`. Từ v46i, cache dùng `total_changes` và `PRAGMA data_version` để nhận ra thay đổi từ cả kết nối hiện tại lẫn kết nối khác. Sau warmup, số truy vấn gom nhóm giảm về 0. Hai cặp đo đảo thứ tự cho trung vị 1,4334 và 1,4313 ms trước sửa, 0,0183 và 0,0184 ms sau sửa. Kiểm tra có dữ liệu dùng `SELECT 1 ... LIMIT 1`.

Ở v46g, Windows từng ghi nhận một mẫu chỉ mục 0/0 khi Linux đổi release. Máy Windows dùng chỉ mục của peer trong lúc chỉ mục cục bộ trống. Từ v46i, khi hỏi peer, truy vấn thống kê chỉ đọc dữ liệu cục bộ của peer để tránh gọi vòng. Khi kết nối lỗi, hệ thống thử lại một lần trong ngân sách 4 giây. Nếu vẫn lỗi, phản hồi chỉ rõ nguồn local và lý do fallback. Đợt đo ổn định không bao gồm việc chủ động restart máy giữa chừng.

## Kiểm thử, đồng bộ và khôi phục

**Windows** chạy bảy nhóm pytest, 345 ca đạt, 93 kiểm thử con đạt, 5 ca bỏ qua, exit 0. Ba ca cần receiver Linux, một ca cần symlink release Linux và một ca Windows bị giới hạn quyền tạo symlink (WinError 1314). **svhome** ban đầu đạt 92 ca và bỏ qua một ca thiếu Pillow. Lần chạy mở rộng cài pytest 9.1.1 và Pillow 13.0.0 vào thư mục tạm, kiểm thêm ba trường hợp đường dẫn và symlink. Kết quả 96 ca đạt, 21 kiểm thử con đạt, không bỏ qua, exit 0. Đây là các nhóm hồi quy chọn theo phạm vi sửa. Các nhóm hai máy có giao nhau. Ngoài các nhóm trên, `tests/test_polyglot_report.py` kiểm tra bộ dữ liệu đã lưu với một ca hợp lệ và 20 ca bị sửa sai có chủ đích. Danh sách tệp có trong `checks` của JSON.

Quy trình tạo gói lấy `git archive` từ tree đã stage, chỉ lấy `chimera_tp` và `chimera_genesis.py`, sau đó `stage_release(..., verify=True)`, đối chiếu từng tệp với gói nhận trên Linux trước khi đổi release. Cả hai lần tạo và nhận gói đều exit 0. Không build lại thư viện native. Ruff `E9,F63,F7,F82,F401` và `git diff --cached --check` đạt. Ba tệp có thay đổi cục bộ từ trước trên Windows được loại khỏi commit và khỏi gói. Mười tệp ngoài Git trên Linux được giữ nguyên khi fast-forward.

- Epoch `infra_polyglot_worker_20261214_v46j`, Git tree `d2d3df8d158135969e964adc7d6752056a0ec82f`.
- SHA-256 thư mục package `dd76fad8cf7df2a31f3e35477dfcccf993b5b6f3772f3d5ebb0dcec85a70e2b1`. Tổng cộng 344 tệp Python ở mỗi máy, gồm 343 trong package. Windows giữ ba artifact native, Linux giữ sáu.
- Windows PID 31784 chạy qua `ChimeraHyperDashboard`, cùng phiên desktop với người gọi. Linux PID 2460851, `chimera-hyper-daemon.service` active, `NRestarts=0` tại thời điểm kiểm tra. Mỗi máy có receipt thành công và chỉ định bản quay lại `infra_polyglot_worker_20261214_v46i`.
- Cấu hình [systemd cho riêng daemon svhome](../../ops/systemd/user/chimera-hyper-daemon.service.d/zzzzz-chimera-agent-memory.conf) vô hiệu hóa hai giá trị jemalloc cụ thể từ cấu hình cũ, chọn pymalloc, một arena glibc và tcache giới hạn. SHA-256 file LF `bec2e13b900f2c8edbccb512e361a9544665ea3dfa9bb2c98503a129b5414921`. Đã xác nhận cấu hình trong tiến trình và giữ `CHIMERA_COMPACT_INDEX_CACHE=1`.
- Muốn quay lại v46i, dùng release conductor trên từng máy để xác minh epoch và ghi desired manifest khi không có phiên remote đang dùng. Chờ watcher, kiểm tra PID mới, receipt, health và chỉ mục. Bản v46i vẫn có lỗi bỏ sót nội suy. Cấu hình allocator dùng chung giữa i và j. Để hoàn tác riêng allocator, đưa đúng drop-in mới ra khỏi thư mục `.service.d`, giữ bản cũ, chạy `systemctl --user daemon-reload` rồi restart dịch vụ trong cửa sổ bảo trì và đo lại.

Khối lượng thử Linux đi qua `peer_guard.limited_command`, `reserve` và kiểm tra lại khi chạy. Cgroup xác nhận memory.max 512 MiB, memory.high 429.494.272 byte, swap.max 0, tối đa 128 task và quota CPU 100%. Trong 50 lượt A/B cuối, nhiệt độ 48–61 °C, load1 tối đa 1,393, RAM khả dụng thấp nhất 7.896,875 MiB. Giá trị P95 lớn nhất của endpoint được guard đo là 28,93 ms. Phạm vi bằng chứng độ trễ này là beacon Chimera.

## Cách kiểm lại

Từ thư mục gốc repo, lệnh sau chỉ đọc JSON. Nó tính lại trung vị, P95, thứ tự cặp, kết quả từng runner và ngưỡng RAM từ các mẫu. Nó không chứng thực nguồn gốc dữ liệu hay thay thế một lần chạy mới.

```powershell
python -I -B scripts/verify_polyglot_report.py docs/reports/CHIMERA_POLYGLOT_WORKER_2026-12-14.json
```

Để tái hiện trên Windows khi đã có hai thư mục release, dùng các lệnh dưới. `--dotnet` cần SDK và khả năng restore các package test. Có thể bỏ cờ này để chạy riêng Node. Chọn tệp đầu ra mới cho mỗi lượt.

```powershell
$releases = Join-Path $env:LOCALAPPDATA 'chimera/releases'
$old = Join-Path $releases 'infra_agent_cycle_20261214_v45c'
$new = Join-Path $releases 'infra_polyglot_worker_20261214_v46j'
python -B scripts/measure_agent_cycle.py $old $new --pairs 7 --cases syntax burst contract patch workflow
python -B scripts/measure_agent_replay.py $old $new --pairs 7 --repeats 32
python -I -B scripts/measure_polyglot_verification.py $new --node-variants --node-batch --dotnet --require-proof
python -I -B scripts/measure_polyglot_verification.py $new --node-variants --node-batch --dotnet --cycle --require-proof
python -B scripts/measure_agent_residency.py --epoch (Split-Path $new -Leaf) --samples 301 --interval 3 --rss-below 80 --peak-below 80 --private-below 100 --min-online 4 --min-files 2818 --min-repos 26 --require-hits --output win-samples.json
```

Đo lại daemon ngay trên svhome bằng Python có psutil. Đổi các mốc số tệp, số repo và số ứng dụng nếu danh mục chuẩn đã thay đổi. Các lượt build và test trên máy này phải vào phiên được guard xác nhận. Script replay tự gọi `limited_command` cho từng probe. Script polyglot yêu cầu gọi `measure` trong phiên đã có `reserve`.

```bash
python3 -B scripts/measure_agent_residency.py --epoch infra_polyglot_worker_20261214_v46j \
  --samples 301 --interval 3 --rss-below 60 --peak-below 80 --private-below 50 \
  --min-online 6 --min-files 2818 --min-repos 26 --require-hits --no-swap \
  --output svhome-samples.json
```

Kiểm tra âm trên hai tiến trình thực đặt lần lượt các giới hạn RSS, peak và private ở 1 MiB. Cả sáu lượt đều trả exit 1 với hai mẫu vượt đúng chỉ số đã chọn. Kiểm tra biến đổi dữ liệu tách riêng xác nhận validator từ chối sai số đo, thiếu repo, tìm kiếm trống, thay SHA đầu vào, bỏ sót test, báo đạt sai, dùng lại bằng chứng ngoài và phiên lặp thiếu lượt. Các biến đổi chỉ áp dụng cho bản sao trong bộ nhớ.
