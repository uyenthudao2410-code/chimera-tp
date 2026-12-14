# Chimera v45c · Đánh giá trước và sau nâng cấp hạ tầng coding agent

**Giữ v45c trên cả hai máy.** Cùng một lỗi được cài sẵn, bản cũ báo đạt ngay từ đầu. Bản mới phát hiện lỗi, nhận ra bản sửa và chỉ dùng lại kết quả khi đầu vào còn phù hợp. Trong bài thử ba lượt, số lần gọi công cụ giảm một nửa. Thời gian xử lý trên Windows giảm 17,4% và trên Linux tăng 5,75%.

Lợi ích rõ nhất là độ tin cậy và mức dùng bộ nhớ của tiến trình chính. Mình chọn chạy kiểm thử tương tác tại máy trạm theo mặc định của luồng mới. Chỉ gửi việc tới `svhome` qua cơ chế nhận việc sẵn có khi cần giải phóng tài nguyên cho máy trạm. Phép đo chưa cho thấy chuyển luồng này sang Linux giúp người dùng chờ ít hơn.

Ngày đo và triển khai là 14/12/2026 theo giờ Việt Nam. Gói Python vẫn ở `18.0.0`. Hai mốc so sánh dùng cùng giao diện sáu công cụ MCP.

- **Trước** · `infra_xray_refresh_20261214_v44`, [mã nguồn 38709cd](https://github.com/uyenthudao2410-code/chimera-tp/commit/38709cd8d19bb469d153ea0c8ea5a72363bee3f5). [Báo cáo phần sửa X-Ray và FTS từ v43 lên v44](./CHIMERA_XRAY_REFRESH_2026-12-14.md) ghi riêng các phép đo làm mới chỉ mục.
- **Sau** · `infra_agent_cycle_20261214_v45c`, [nâng cấp 5f3ff05](https://github.com/uyenthudao2410-code/chimera-tp/commit/5f3ff05c750a1bba563e9b39b2966f1d9e207b69) và [sửa thứ tự chọn test 638b9f1](https://github.com/uyenthudao2410-code/chimera-tp/commit/638b9f151f0c6ebb52c0955f4a0bbf593b512cf6). [Toàn bộ thay đổi mã](https://github.com/uyenthudao2410-code/chimera-tp/compare/38709cd8d19bb469d153ea0c8ea5a72363bee3f5...638b9f151f0c6ebb52c0955f4a0bbf593b512cf6) nằm trên nhánh `codex/workstation-integration-20261127`.

## Kết quả trên cùng đầu vào

[Chương trình đo](../../scripts/measure_agent_cycle.py) chạy sáu bài thử riêng, mỗi bài bảy cặp đảo thứ tự AB, BA. Mỗi quan sát dùng tiến trình mới. Tổng cộng 84 quan sát trên mỗi máy, 168 trên hai máy. Các số bên dưới là trung vị nếu không ghi khác. P95 dùng thứ hạng gần nhất, tức giá trị lớn nhất trong bảy mẫu. Số mẫu này chưa đủ để suy rộng độ trễ đuôi dài của hệ thống vận hành 24/7.

**Độ đúng lặp lại ở cả bảy cặp trên mỗi máy.** Khi chỉ đổi môi trường, số trạng thái được xác nhận đúng tăng từ 4/6 lên 6/6. Với nhóm lệnh có quan hệ phụ thuộc, đổi môi trường rồi sửa một tệp nằm sâu cho kết quả 1/3 → 3/3. Trong quy trình kiểm tra lỗi, sửa và kiểm tra lại, kết quả tăng từ 2/3 lên 3/3. Một tiến trình `unittest` độc lập, tách bộ nhớ đệm bytecode, xác nhận thứ tự mong đợi là lỗi, đạt, đạt.

**Khối lượng giao tiếp.** Mỗi quy trình giảm từ 6 xuống 3 lần gọi và từ 9 xuống 4 đoạn mã. JSON tuần tự hóa giảm từ 4.697 xuống 4.030 byte trên Windows và từ 4.438 xuống 3.967 byte trên Linux. Đây là kích thước kết quả trong bài thử, chưa tính giao thức mạng, số token của mô hình hay chi phí API.

### Máy trạm Windows

- Ba lượt xử lý mất 481,713 → 397,833 ms, nhanh hơn ở cả 7 cặp. P95 giảm từ 532,447 xuống 456,954 ms. Lượt đầu giảm từ 303,657 xuống 210,102 ms. Lượt sau chỉnh sửa tăng từ 173,758 lên 177,743 ms. Lượt lặp tăng từ 4,992 lên 10,112 ms.
- Đỉnh RSS của tiến trình chính trong quy trình này giảm từ 148,95 xuống 36,35 MiB. Bộ nhớ riêng cuối lượt giảm từ 179,83 xuống 25,09 MiB. Đỉnh RSS lấy mẫu trên cả cây tiến trình giảm từ 178,70 xuống 66,03 MiB. CPU của tiến trình chính giảm từ 218,75 xuống 78,12 ms.
- Kiểm tra hợp đồng trên tệp lớn mất 2.220,393 → 1.754,088 ms. Mô phỏng áp dụng bản vá với kiểm tra nghiêm ngặt mất 2.323,589 → 1.894,905 ms. Đỉnh RSS tiến trình chính tương ứng là 155,05 → 36,66 MiB và 157,67 → 42,67 MiB. Cả hai phép thử chuyển từ báo lỗi sai sang đạt.
- Với kiểm tra hợp đồng, đỉnh RSS lấy mẫu của cả cây giảm từ 153,50 xuống 100,07 MiB. CPU tiến trình chính giảm từ 2.203,12 xuống 15,62 ms. Worker mới dùng 1.640,62 ms CPU và đạt đỉnh 62,36 MiB. Phần việc phân tích vẫn tiêu thụ tài nguyên.
- Khi chỉ kiểm tra cú pháp tệp lớn, thời gian tăng từ 103,459 lên 195,955 ms. Đỉnh RSS chính giảm từ 74,30 xuống 36,52 MiB nhưng đỉnh cả cây tăng từ 70,76 lên 90,51 MiB. Năm truy vấn truy vết mã mất 1.541,522 → 1.537,045 ms, chênh lệch quá nhỏ để kết luận tăng tốc.

### Máy chủ Linux

- Ba lượt xử lý mất 190,548 → 201,503 ms, chậm hơn ở cả 7 cặp. P95 tăng từ 197,421 lên 203,148 ms. Lượt đầu là 99,769 → 107,021 ms, sau chỉnh sửa là 88,859 → 90,186 ms và lượt lặp là 1,421 → 3,323 ms.
- Đỉnh RSS trong quy trình ba lượt gần như giữ nguyên, 37,89 → 38,07 MiB. CPU tiến trình chính tăng từ 19,23 lên 34,01 ms. Kiểm tra hợp đồng giảm từ 1.502,627 xuống 1.471,247 ms và đỉnh RSS giảm từ 162,72 xuống 38,50 MiB. Worker mới đạt 60,12 MiB và dùng 1.347,50 ms CPU. CPU tiến trình chính khi kiểm tra hợp đồng giảm từ 1.501,81 xuống 13,80 ms.
- Mô phỏng áp dụng bản vá tăng từ 1.612,108 lên 1.701,259 ms, đỉnh RSS chính giảm từ 165,71 xuống 44,67 MiB. Kiểm tra riêng cú pháp tăng từ 119,688 lên 194,109 ms. Năm truy vấn truy vết mất 1.845,159 → 1.847,779 ms. Linux không có mẫu tổng RSS cả cây tương đương Windows.
- Trong 84 quan sát cuối, các lần kiểm tra của máy nhận ghi nhận tải một phút tối đa 0,961, nhiệt độ tối đa 68°C, RAM khả dụng tối thiểu 7.846 MiB và P95 dịch vụ beacon cao nhất 8,29 ms khi làm tròn lên. Một đợt thử trước đó đã dừng do áp lực I/O. Sau khi tải hạ, dữ liệu tạm được chuyển sang `/dev/shm` và chạy lại đầy đủ. Không nới ngưỡng. Giới hạn cgroup đã xác nhận gồm 512 MiB RAM, CPU 100%, 128 tác vụ và 0 swap.

**Chi phí kiểm tra đầu vào.** Lượt sử dụng lại kết quả đơn tăng từ 1,746 lên 4,684 ms trên Windows và từ 0,442 lên 1,729 ms trên Linux. Toàn bộ bài kiểm tra thay đổi đầu vào tăng từ 284,313 lên 508,094 ms và từ 124,779 lên 246,361 ms. Bản cũ bỏ qua một số lần chạy đáng lẽ phải diễn ra nên không thể coi toàn bộ phần chênh này là chi phí băm.

Thời gian ba lượt là tổng thời gian gọi trong runtime, loại phần kiểm tra độc lập, thời gian mô hình suy luận và mạng. Tiến trình đo dùng Python với `-I -B -S`. Phép đo cây tiến trình Windows lấy mẫu cách nhau khoảng 5 ms, có thể bỏ lỡ đỉnh ngắn và đếm lặp trang chia sẻ. RSS là phần bộ nhớ đang cư trú, bộ nhớ riêng có định nghĩa khác. Mức trần 80 MiB áp dụng cho daemon. Không cộng các đỉnh riêng đạt ở các thời điểm khác nhau.

## Vì sao kết quả cũ có thể sai

**Kết quả kiểm thử bị dùng sai chỗ.** Đổi biến môi trường, sửa tệp phụ thuộc nằm sâu hoặc sửa mã giữ nguyên thời gian và số byte đều có thể làm câu trả lời đổi. Cơ chế cũ vẫn có thể dùng kết quả thành công trước đó, hoặc Python nạp bytecode cũ. Một lỗi khác nằm trong worker pytest chạy lâu, nơi module phụ thuộc của lượt trước còn ở trong bộ nhớ.

Bản này băm nội dung đầu vào bằng SHA-256, đưa cấu hình chạy, định danh trình chạy và môi trường vào khóa. Định danh môi trường dùng khóa ngẫu nhiên trong tiến trình. Biên nhận không chứa giá trị biến môi trường. Chỉ kết quả đạt trên đầu vào ổn định mới có thể tái sử dụng trong 60 giây. Nếu lần kiểm tra lại phát hiện đầu vào thay đổi trong lúc chạy thành công, kết quả là `inputs_changed` và có thể thử lại. Lệnh tùy ý cần khai báo `cacheable=true` khi bảo đảm tính xác định, trừ phép thử in hằng đơn giản. Các lệnh dựa vào mạng, thời gian, dịch vụ bên ngoài hoặc dữ liệu ngoài kho không nên bật tùy chọn này.

Khi vượt 4.096 mục, 32 MiB, gặp liên kết hoặc không đọc đủ, hệ thống bỏ tái sử dụng kết quả. Vẫn có thể chạy kiểm tra trực tiếp. Biên nhận có `reusable=false` không chứng minh đầu vào bất biến suốt quá trình. So sánh trước và sau cũng không phát hiện chắc chắn một lần thay đổi rồi khôi phục trong khoảng giữa. Chỉ tính áp lực bộ nhớ Windows khi đã xác định được nơi có thể nhận tác vụ. Một repo không có bản sao phù hợp tiếp tục dùng kiểm tra cục bộ.

**Bộ chọn test bỏ sót lỗi.** Bài thử có bảy test không liên quan đứng trước test đích theo thứ tự tên. Mã cũ chọn sáu test đầu và báo đạt dù hàm tính sai. Giờ bộ chọn lần theo các lệnh import ngược từ tệp sửa, kể cả import tương đối và vòng phụ thuộc. Test vừa thất bại, test đang sửa và test trùng tên được ưu tiên. Nếu lần chạy trước thất bại mà lần này thiếu tệp test đó, agent trả `prior_tests_not_verified`. Khi `unittest` báo chạy 0 test, kết quả là `no_tests_run`, kể cả lúc trình chạy trả mã 0.

**Bộ nhớ tăng đột biến.** X-Ray từng khởi tạo trình điều khiển CUDA ngay cả khi chỉ đọc vài dòng. Bây giờ việc khởi tạo được hoãn tới lúc gắn dữ liệu lên GPU. Bộ kiểm tra hợp đồng Python dùng ngân sách phân tích nội tuyến khoảng 24 KiB, kể cả các module phải đọc thêm. Tệp lớn được xử lý trong tiến trình con ngắn hạn. Bản sửa cũng thu hẹp suy luận kiểu theo nhánh, phép gán và phạm vi hàm. Trên cùng tệp `streamable_mcp.py` của v44, hai chẩn đoán sai về phương thức và một chẩn đoán sai về khóa từ điển biến mất. Test có lỗi thật về phương thức vẫn bị chặn.

**Đồng bộ bản chạy.** Trước khi nâng cấp, `svhome` chạy v44 nhưng `releases/current` vẫn trỏ v43. Trình theo dõi mới so khớp chính xác tên bản, yêu cầu số đo RSS hợp lệ và chỉ cập nhật liên kết Linux sau khi kiểm tra dịch vụ. Đã thử cả trường hợp sửa liên kết khi daemon đang chạy đúng và trường hợp quay lui trong thư mục thử nghiệm.

## Kiểm tra bổ sung trên chính kho Chimera

Trong bản trung gian v45b, một module trung gian dùng chung nối `agent_cycle.py` tới 101 test. Tệp `tests/test_agent_cycle.py` bị đẩy ra khỏi 24 vị trí đầu. Mình xuất sạch các tệp Python từ cây Git của v45c, dùng chung 625 tệp cho cả hai thuật toán và tìm được 29 cặp module có `tests/test_<tên>.py` tương ứng.

Trong v45b, test cùng tên đứng đầu ở 17/29 cặp và nằm trong 5 vị trí đầu ở 26/29 cặp. Trong v45c, cả 29/29 đều đứng đầu. Với `agent_cycle.py`, lần quét đầu mất 344,264 → 278,900 ms. Trung vị chín lượt kế tiếp giảm từ 103,050 xuống 70,803 ms. Ba module lớn trước đây bị phân tích lại mỗi lần, nay cả ba có thể dùng lại thông tin import. Số này đo thời gian chọn test trên Windows, chạy v45b rồi v45c. Nó không đo độ bao phủ hay xác suất bắt được lỗi bất kỳ.

Bộ chọn Python xét tối đa 2.048 tệp, 32 MiB nguồn, một MiB mỗi tệp, 16.000 mục thư mục và giới hạn trọng số ước tính cho thông tin import. Mặc định chọn tối đa 12 test, trần là 24. Import động, plugin, mã sinh tự động và thay đổi ngoài Python có thể nằm ngoài đồ thị. Hãy xem `plan.warnings`, `plan.matched` và các đường dẫn trong `plan.evidence` khi quyết định chạy thêm test. Khi phát hành vẫn cần bộ kiểm thử tích hợp.

## Kiểm chứng trên bản phát hành

**Gói chạy.** `ReleaseConductor.stage_release(..., verify=True, write_desired=False)` đóng gói từ `git archive` của cây `b390c68832d33dea8b59bd22a7a185516e3f50d1`. Phép dựng và xác minh trả mã 0. Đã so 334 tệp Python trong gói cùng `chimera_genesis.py` với các blob Git, giữ nguyên nhị phân riêng của từng máy. SHA-256 cây gói trên hai máy là `4170bfd7ecb6f2bee3ebc239405e77e7f29f04eb5e140ae9318bd99ab735e35e`. Không biên dịch lại DLL hay thư viện Linux.

**Kiểm thử có chọn lọc.** Trên Windows, chạy `python -I -B -c` nạp đúng gói đã đóng và `pytest.main` với `-q -rs --tb=short --disable-warnings`. Chín nhóm đều trả mã 0, 276 test đạt, 5 bỏ qua. Ngoài ra có 65 kiểm tra con đạt. Nhóm tương thích dùng bộ lọc nên còn 30 ca không chọn. Tên tệp và bộ lọc nằm trong `test_groups` của tệp JSON. Ruff với `--select=E9,F63,F7,F82,F401` và `git diff --cached --check` đều trả mã 0 ở các tệp trong phạm vi công việc.

Trên `svhome`, chạy 25 ca `unittest` dưới cgroup đã xác minh, mã 0 và không bỏ qua. Bốn ca chỉ chạy được trên Linux đã được kiểm tra ở đây. Một ca Windows liên quan tạo symlink vẫn chưa thực hiện được vì tài khoản gặp `WinError 1314`. Không cộng trùng số test giữa các nền tảng. Không có lượt GitHub Actions cho sự kiện push của hai commit mã nguồn tại lúc kiểm tra.

**Thử phương án thay thế.** Trong năm vòng trên một hàm tính bình phương tổng hợp, trung vị của bản đối chứng là 191,47 ms và bản đối chứng lặp là 188,54 ms. Dùng phép nhân cho kết quả tương đương ở hai bộ dữ liệu, mất 59,90 ms và được đưa vào danh sách xem xét. Biến thể trả hằng số bị loại khi đổi dữ liệu. Biến thể tương đương chậm hơn mất 372,38 ms. Phát hiện 1/1 lỗi cố ý. Kho gốc giữ nguyên, `promoted=false`. Tỷ lệ 3,20 lần chỉ áp dụng cho ví dụ này.

## Trạng thái vận hành sau khi chuyển bản

Trên mỗi máy, `DESIRED_RELEASE.json` khớp tên bản trong beacon và `RELEASE_RECEIPT.json` báo `ok=true`, `rolled_back=false`. Mốc quay lui trực tiếp là `infra_agent_cycle_20261214_v45b`. Sáu công cụ MCP có tổng lược đồ 10.676 byte theo cách tuần tự hóa của test, giới hạn 10.796 byte. Chưa kích hoạt quay lui trên máy thật.

- **Windows** · Python 3.11.7, SQLite 3.43.1. Tác vụ `ChimeraHyperDashboard` phục vụ PID 42088 trong cùng phiên với máy trạm. Kiểm tra MCP qua HTTP trên thư mục tạm chạy đủ 12 lượt. Lượt lỗi 809,29 ms, lượt sửa 691,59 ms, mười lượt dùng lại có trung vị 20,48 ms. Số đoạn đọc ở ba lượt đầu là 3, 1, 0. Ba lần mô phỏng bản vá lớn đều đạt, tệp giữ nguyên. Qua MCP trên kho thật, `test_agent_cycle.py` đứng đầu, số tệp phân tích lại trong ba lượt là 625, 0, 0.
- **svhome** · Python 3.14.4, SQLite 3.46.1. Dịch vụ `chimera-hyper-daemon.service` có PID 2300743, `NRestarts=0` tại lúc kiểm tra. Thư mục làm việc và `releases/current` cùng trỏ v45c. Mười lượt đọc lặp HTTP có trung vị 3,26 ms. Lệnh xác minh trực tiếp ngoài vùng được cấp trả `guarded_build_required`. Khi thực thi bằng chính gói đang chạy trong vùng đã cấp, cả ba trạng thái đều đúng, tổng 207,411 ms. Bài thử 0 test bị từ chối. Chỉ mục giữ 2.818 tệp thuộc 26 kho, truy vấn kiểm tra trả đủ 3 kết quả yêu cầu.

Trước khi chuyển bản, Windows có 3/5 ứng dụng trực tuyến và Linux có 6/6. Cả hai trở lại đúng các mức này sau khi đăng ký lại. Hai ứng dụng Windows còn ngoại tuyến tại lúc kiểm tra là `lavitak` và `workbuddy2api-hub`. Chưa kiểm thử nghiệp vụ riêng của các ứng dụng.

Bản v44 trước chuyển có đỉnh RSS kể từ khởi động 152,36 MiB trên Windows và 70,10 MiB trên Linux. Tuổi tiến trình và tải hai thời điểm khác nhau. Dùng phép đo A/B trên cùng đầu vào ở trên để so hiệu năng.

**Theo dõi sau kích hoạt.** Lấy 61 mẫu trên mỗi máy cách nhau 3 giây trong 180 giây, gọi beacon và `/api/health` ở từng lượt. Cả 122 lượt đều đạt, mỗi máy giữ nguyên một PID. Trên Windows, RSS trung vị 39,43 MiB, đỉnh hệ điều hành ghi nhận 57,56 MiB, bộ nhớ riêng trung vị 51,32 MiB và P95 phản hồi beacon 28,00 ms. Trên Linux, các số tương ứng là 63,77 MiB, 65,66 MiB, 43,72 MiB và 4,63 ms. Cả hai dưới trần 80 MiB. Linux vẫn cao hơn mục tiêu 60 MiB. Ba phút kiểm tra này chưa đánh giá được rò rỉ bộ nhớ dài hạn hoặc mức tải đồng thời kéo dài.

**Ưu tiên tiếp theo.** Giữ kiểm tra đầy đủ khi đầu vào đổi. Nếu tối ưu thêm, nên đo chi phí khởi động worker trên các nhóm tệp có kích thước khác nhau và độ trễ của Linux khi nhiều công việc cùng tới. Đặt điều kiện giữ nguyên khả năng phát hiện lỗi, bao gồm ca đổi môi trường, tệp cùng kích thước, 0 test và test từng thất bại bị xóa.

## Gọi từ coding agent

Dùng công cụ hiện có `chimera_hive_cortex`. Ví dụ chạy trực tiếp trên máy Windows đã cập nhật.

```json
{
  "repo": "E:\\DEV\\chimera-tp",
  "action": "agent_cycle",
  "goal": "inspect",
  "conversation_id": "review-20261214",
  "changed_files": ["chimera_tp/omega_spine/agent_cycle.py"],
  "test_limit": 5
}
```

Lượt sau giữ `repo`, `conversation_id` và danh sách tệp, gán `previous` bằng `context_id` vừa nhận. Dùng `goal=verify` để chạy test. Truyền `hypothesis` nếu cần theo dõi giả thuyết, `force=true` nếu cần chạy lại. Tra `verify.receipt` để biết bằng chứng còn dùng lại được hay không. Mỗi lượt trả tối đa bốn đoạn đầu tệp cần đọc. Bộ nhớ ngữ cảnh trong tiến trình giữ 32 lượt, thời hạn 30 phút. Khởi động lại sẽ mất ngữ cảnh.

`goal=review` tóm tắt tối đa 96 quan sát gần nhất trong tiến trình. Số liệu có thể chịu ảnh hưởng của tác vụ khác chạy đồng thời. `goal=trial` dùng các bản sao tạm, lặp bản đối chứng, kiểm tra biến thể lỗi cố ý và đối chiếu thêm đầu ra trên dữ liệu giữ riêng. Kết quả chỉ đưa ra đề nghị xem xét. Không có bước tự ghi ứng viên thắng vào kho.

Trên Linux, gọi trực tiếp `inspect` và `review` qua daemon. `verify` và `trial` của luồng này cần tiến trình đã được `peer_guard` cấp tài nguyên và kiểm chứng giới hạn cgroup. Nếu nhận `guarded_build_required`, agent phải gửi việc qua luồng nhận việc đã được cấp tài nguyên hoặc chạy tại máy trạm.

## Cách đo lại

Trên Windows dùng hai thư mục phát hành đã giữ lại. Dùng tên tệp đầu ra mới mỗi lần.

```powershell
$root = Join-Path $env:LOCALAPPDATA 'chimera\releases'
$old = Join-Path $root 'infra_xray_refresh_20261214_v44'
$new = Join-Path $root 'infra_agent_cycle_20261214_v45c'
$out = Join-Path $env:TEMP ("chimera-ab-" + [guid]::NewGuid() + ".json")
python -B scripts/measure_agent_cycle.py $old $new --pairs 7 --output $out
```

Trên `svhome`, từ thư mục mã nguồn, chạy từng tiến trình trong giới hạn của máy nhận. Đoạn dưới ghi mỗi mẫu thành một dòng JSON ra đầu ra chuẩn và dừng khi một mẫu không được cấp tài nguyên hoặc thất bại.

```python
import subprocess
import sys
from pathlib import Path
from chimera_tp.platform import peer_guard as pg

root = Path.home() / ".local/share/chimera/releases"
old = root / "infra_xray_refresh_20261214_v44"
new = root / "infra_agent_cycle_20261214_v45c"
script = Path("scripts/measure_agent_cycle.py").resolve()
cases = ("verify", "workflow", "syntax", "contract", "patch", "surgical")
for pair in range(7):
    for case in cases:
        for version in ((old, new) if pair % 2 == 0 else (new, old)):
            args = [sys.executable, "-I", "-B", "-S", "-c",
                    "import os,runpy,sys;os.environ['TMPDIR']='/dev/shm';"
                    "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')",
                    str(script), str(old), str(version), "--probe", case]
            cmd = pg.limited_command(args, pg.launch_policy(pg.DEFAULT_ROOT))
            subprocess.run(cmd, check=True, cwd=new, timeout=70)
```

Tệp [số liệu theo từng cặp](./CHIMERA_AGENT_CYCLE_2026-12-14.json) lưu mỗi đại lượng số thành mảng theo thứ tự cặp. Giá trị phân loại giống nhau ở cả bảy quan sát được lưu một lần. Có thể tính lại trung vị bằng `statistics.median` và P95 bằng `max` riêng với cỡ mẫu này.
