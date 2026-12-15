# CHIMERA-TP 18.0.0 · Nghiệm thu bản 62e ngày 15/12/2026

**Windows và `svhome` đang phục vụ bản 62e.** Mục tiêu RAM ổn định dưới 60 MiB trên `svhome` **đạt trong 50 phút quan sát**. Với C# trên daemon thật, 32/32 lượt sửa khi worker còn hoạt động và 7/8 lượt sửa sau khi worker tự đóng hoàn thành dưới 5 giây. Khởi động lại trình biên dịch vẫn có đợt chậm. Dữ liệu chưa cho phép cam kết mọi lượt dưới 5 giây hay tăng tốc toàn hệ thống 10 lần.

[Mã đã triển khai](https://github.com/uyenthudao2410-code/chimera-tp/commit/b5571ceb3f1dd353549080f8f844c86783bbaad1) · [Dữ liệu đo](CHIMERA_VERIFIED_SCOPE_2026-12-15.json) · [Trình kiểm chứng](../../scripts/verify_scope_report.py) · [Kiểm thử chống sai lệch](../../tests/test_scope_report.py)

Trong các cặp số dưới đây, số đầu là trung vị và số sau là P95, tức ngưỡng bao phủ ít nhất 95% số lần đo. P95 lấy phần tử ở vị trí làm tròn lên của 0,95 × số mẫu sau khi sắp tăng dần. Với 4 hay 8 mẫu, P95 chính là giá trị lớn nhất. Mỗi nhóm dùng toàn bộ lượt đã thu của phép đo đó, bao gồm cả lượt chậm.

## RAM và độ ổn định trên hai máy

Đối chiếu cùng 50 phút đầu với cùng nhịp 30 giây, 101 điểm mỗi phiên bản, RSS của daemon Linux giảm từ **58,88 / 60,09 xuống 57,21 / 57,70 MiB**. RSS là lượng RAM vật lý mà tiến trình đang giữ. Bản 62e được lấy mẫu từ 15 giờ 23 phút 47 giây đến 16 giờ 13 phút 47 giây trên Linux và từ 15 giờ 24 phút 43 giây đến 16 giờ 14 phút 44 giây trên Windows, giờ Việt Nam. Sau 47 phút 30 giây, đúng lúc bản 61f lần đầu ghi nhận RSS trên 60 MiB, bản cũ dùng 60,19 MiB và bản mới dùng 57,54 MiB. Hai phiên có tải nền khác nhau. Thử nghiệm tách biệt bên dưới giúp kiểm tra riêng ảnh hưởng của mã mới.

- **`svhome`** có 301 lần đọc cách nhau 10 giây. RSS đạt 57,21 / 57,84 MiB, 0 mẫu từ 60 MiB trở lên. Trong 10 phút cuối, hai số này là 57,27 / 58,01 MiB. Đỉnh do hệ điều hành ghi lại là **60,07 MiB**, có thể cao hơn các điểm lấy mẫu. Giới hạn đỉnh của daemon là 80 MiB.
- **Đối chiếu Linux** dùng 301 lần đọc bảng trang qua `smaps_rollup`. RSS là 57,23 / 57,90 MiB, PSS là 42,37 / 43,14 MiB. PSS phân bổ các trang dùng chung theo tỷ lệ. `VmSwap`, `SwapPss` và `memory.swap.current` đều bằng 0. Trong 11 lần kiểm tra ánh xạ, vùng chia sẻ `chimera_nixl_ring.bin` có tối đa 204 KiB swap. Đỉnh cả cgroup là 101,32 MiB, bao gồm bộ nhớ ngoài daemon.
- **Windows** có 301 mẫu, RSS đạt 32,64 / 46,32 MiB và đỉnh 62,36 MiB. Bộ nhớ của compiler, MSBuild và tiến trình test được tính riêng trong phép đo cây tiến trình.
- **Tải chủ động** gồm 201 lần thăm dò trong 10 phút trên mỗi máy. P95 RSS Linux từ 57,27 xuống 55,67 MiB. Trên Windows, P95 từ 46,03 lên 48,55 MiB.
- **Thử nghiệm Linux cách ly** đảo thứ tự hai bản qua 6 cặp cùng chuỗi tải. RSS trung vị cuối vòng từ 51,46 xuống 48,76 MiB. Bản mới dùng ít RAM hơn ở 6/6 cặp.

Bản 61f đã có 187 mẫu Linux trong 93 phút, RSS 59,68 / 60,68 MiB và đỉnh 63,47 MiB. Hai chuỗi cũ kết thúc khi đổi PID. Kết luận 50 phút của 62e chỉ áp dụng cho thời gian đã quan sát. Chưa có phép đo 9 giờ liên tục của 62e.

Phần giảm RAM đến từ tách dịch vụ chỉ đọc khỏi bộ định tuyến đầy đủ, dùng chung các kho dữ liệu và chỉ nạp bộ đọc tài liệu hay kho chứng thư TLS khi cần. Các ca kiểm thử bao gồm đọc DOCX, xử lý HTTPS, chuyển tiếp proxy và khôi phục trạng thái.

## C# trên daemon Windows thật

Fixture dùng .NET SDK 10.0.102 với bốn dự án `Core`, `Api`, `Direct.Tests` và `Indirect.Tests`. Khi `Core` đổi kết quả từ 3 thành 2, test trực tiếp vẫn đạt, test qua `Api` phải thất bại. Chuỗi sửa đổi giữ nguyên độ dài và thời gian sửa tệp. Hệ thống đối chiếu nội dung, kết quả build, danh sách test và PID chạy test. Các kết quả kiểm thử trong phép đo đều có `cache_hit=false`.

### Tám phiên độc lập với thời gian chờ thật

Bốn cặp phiên đảo thứ tự gọi trực tiếp và gọi qua coding agent. Mỗi phiên dùng dự án mới, chạy một lượt lạnh và bốn lượt sửa, chờ worker tự đóng sau khoảng 45 giây, sửa thêm một lần rồi xác nhận worker mới cũng tự đóng. Đồng hồ đo từ lúc ghi thay đổi tới khi nhận phản hồi MCP. Thời gian chủ động chờ worker đóng được ghi riêng. Không thay đổi chính sách CPU của máy. Thứ tự các cặp là agent/trực tiếp, trực tiếp/agent, agent/trực tiếp, trực tiếp/agent. Trong mỗi dự án, thay `Core/Calc.cs` theo chuỗi `2 → 3 → 2 → 3 → 2`, đợi compiler đóng rồi chuyển sang `3`. Đường agent truyền tiếp `context_id` từ lần trước. Các lần gọi đều chọn `offload=local`.

- **Worker đang chạy** có 32 lượt sửa, 1,061 / 2,964 giây, chậm nhất 3,288 giây. Mục tiêu P95 dưới 3 giây đạt. Đường trực tiếp có 1,052 / 1,735 giây, qua agent có 1,076 / 3,288 giây. Riêng P95 của agent vẫn vượt 3 giây.
- **Sau khi worker tự đóng** có 8 lượt, 3,608 / 8,115 giây. 3/4 lượt trực tiếp và 4/4 lượt qua agent dưới 5 giây. Lượt lâu nhất mất 8,115 giây, trong đó build chiếm 6,835 giây và test chiếm 1,000 giây. Vẫn chỉ biên dịch lại `Core` và chạy cả hai bộ test.
- **Khởi động lạnh** có 4/8 lượt dưới 5 giây, 4,958 / 10,312 giây. Mốc này bao gồm build cả bốn dự án và tách riêng khỏi vòng sửa gia tăng.

**Thời gian tăng ở đâu?** Khi worker đang chạy, bước build có trung vị 0,428 giây. Sau khi worker đóng, trung vị build lên 2,842 giây. Thời gian chạy test tương ứng chỉ đổi từ 0,443 sang 0,477 giây. Lượt lạnh chậm nhất dành 9,022 giây cho build. Riêng lượt sửa chậm nhất khi worker còn chạy lại mất 1,756 giây cho test và 1,074 giây cho build. Số đo cho thấy cần tách công việc của compiler và bộ chạy test khi tìm nguyên nhân. Chưa có đủ bằng chứng để quy mọi lượt chậm cho một tiến trình nền cụ thể.

### Các lần đo trước và sau khi chuyển bản

Lần đầu trên 61f có bốn lượt sửa với 0,976 / 1,015 giây. Lần đầu trên 62e chậm hơn, ở mức 1,595 / 4,272 giây. Trong lượt chậm nhất, riêng chạy test mất 2,715 giây. Đo lại 62e sau khi kết thúc lượt thử worker hết hạn cho kết quả 1,027 / 1,163 giây. Thời gian sau khi worker đóng lần lượt là 2,973, 4,175 và 4,295 giây. Cả ba lần đều kiểm tra quá trình tự đóng và thay PID. Chênh lệch của ba lần đo riêng lẻ chưa đủ để quy nguyên nhân cho một thay đổi mã cụ thể.

### Tác động của từng thay đổi trong phòng thử nghiệm

- **Đọc danh sách test từ metadata**. Trong 24 cặp `qa60a → qa61c`, lệnh lạnh giảm từ 4,921 / 5,707 xuống 4,302 / 4,862 giây. Số tiến trình trung vị từ 13 xuống 6. Trung vị đỉnh RSS lấy mẫu của cả cây từ 384,68 xuống 286,58 MiB. Với kiểu test chưa hỗ trợ, hệ thống dùng VSTest.
- **Khởi động Roslyn song song với MSBuild**. Trong 24 cặp `qa61f → qa62b`, lệnh lạnh từ 4,399 / 5,390 xuống 4,036 / 4,996 giây. 20/24 cặp nhanh hơn, 23/24 dưới 5 giây, chậm nhất 5,045 giây. Tổng CPU tăng từ 138,25 lên 141,33 giây, tương đương 2,2%. Số tiến trình trung vị tăng từ 6 lên 7. Trung vị đỉnh RSS toàn cây từ 285,44 xuống 280,08 MiB.
- **Vòng sửa khi worker còn sống**. Trong cùng phép đo trên, 48 lượt mỗi bên từ 849,78 / 1018,08 xuống 841,40 / 1004,55 ms. Cả 48 lượt ở mỗi bên đều dưới 5 giây. Phép đối chiếu riêng `qa60a → qa62b` với 32 lượt mỗi bên cho 964,32 / 1246,71 và 931,76 / 1116,11 ms.
- **Dùng lại sản phẩm build đã xác minh**. Với 16 lượt mỗi bên sau khi đóng worker, thời gian từ 4,994 / 6,469 xuống 3,070 / 3,797 giây. Số lần biên dịch giảm từ 56 xuống 16. 16/16 lượt sau nâng cấp dưới 5 giây.

Đây là các phép so sánh riêng trên những bản trung gian. Không nhân các tỷ lệ với nhau. Thời gian lệnh lạnh trong thử nghiệm có bộ quan sát riêng chỉ tính lời gọi công cụ, loại thời gian bắt tay của bộ quan sát và ghi riêng thời gian restore.

### Trường hợp còn vượt ngưỡng

Phép thử rút thời gian nghỉ xuống 0,65 giây tạo 192 giao dịch và 152 lần worker đóng ở mỗi phiên bản. Nhóm bật khôi phục trên `qa62b` vượt hoặc bằng 5 giây ở 4/24 lượt sửa khi các bộ kiểm thử khác đang chạy. Trên `qa62e`, trung vị/P95 khi tắt khôi phục là 4,706 / 6,415 giây và khi bật là 3,339 / 8,039 giây. Có **3/24 lượt sửa ở nhóm bật vẫn trượt ngưỡng**, chậm nhất 8,928 giây. Ba lượt này liên tiếp trên đường agent ở cặp cuối. Lỗi `idle edit deadline` được giữ nguyên trong kết luận.

Khi chỉ bản sao DLL ở phía tiêu thụ hỏng, 8 lần khôi phục có chứng cứ đều không cần biên dịch. Khi cả DLL gốc hỏng, hệ thống biên dịch lại 32 dự án trong 8 ca. Không chấp nhận nguồn sản phẩm thiếu tin cậy để đạt chỉ tiêu thời gian.

## Độ chính xác và hiệu quả của coding agent

C# đạt đúng kết quả mong đợi ở 56 ca đồ thị, 43 ca adapter, 27 ca đọc metadata và 6 ca kiểm tra test thực sự chạy lại. Phép kiểm độc lập qua VSTest có 6 giao dịch, từ chối cả 2 tình huống cố tình làm mất test. Trình kiểm chứng ngoại tuyến cũng kiểm tra mã băm nội dung và PID của lần khởi động compiler khi phải quay về VSTest. Đã tái hiện và sửa lỗi đọc `false` như mã thoát 0, đếm giá trị boolean như số test và chấp nhận lệnh biên dịch dùng trùng PID với lệnh chạy test. Các kiểm tra này áp dụng cho bằng chứng lưu trên đĩa.

JavaScript và TypeScript đạt **27/27 kết quả mong đợi trên daemon Windows**. Trên `svhome`, cùng chuỗi đạt **27/27** trong một tiến trình cách ly dùng đúng gói 62e, Node v24.22.2, giới hạn 1 CPU và 512 MiB RAM, không cấp swap. `peer_guard` kiểm tra trước và sau lần chạy, cùng 8 điểm kiểm trong phiên. Phép đo Linux đi qua MCP nội bộ của tiến trình thử nghiệm. Các ca bao gồm lỗi gián tiếp CommonJS, lỗi cú pháp JSX/TSX và lỗi kiểu với TypeScript 5.9.3. Cả hai đường gọi đều có ca lỗi xen giữa ca thành công. Linux kiểm tra đúng 12/12 lượt đọc liên tiếp với nội dung dài 11.399 ký tự đổi trong cùng timestamp.

X-Ray thực hiện 520 giao dịch mỗi lần, cùng kích thước và timestamp. Không phát hiện sai lệch ở symbol, đoạn mã, cấu trúc, kết quả tìm kiếm hay SHA-256. Độ trễ từ 15,76 / 18,55 ms trên 61f lên 20,89 / 39,09 ms trên 62e. Lần đo lại cho 21,70 / 31,08 ms. Đây là điểm giảm hiệu năng cần theo dõi. Ở đường SDK, 225 giao dịch gồm 1.350 thao tác mỗi bản cho 35,04 / 49,32 và 28,89 / 52,41 ms mỗi giao dịch. Trung vị giảm nhưng P95 tăng.

## Sự cố chuyển tiếp và các tác vụ dữ liệu

Trước khi sửa, nhật ký sự cố Linux ghi tối đa 763 luồng, 1024 mô tả tệp và đỉnh 200,40 MiB. Trong mô hình hai máy chủ cách ly, mã cũ đi qua lại đến chặn an toàn ở lượt thứ 6. Với đúng gói 62e của từng máy, yêu cầu có thể xử lý tại chỗ dừng sau 1 lượt, yêu cầu cần máy kia dừng sau 2 lượt. Mỗi yêu cầu được giao đúng một lần. Khi đã chuyển tiếp, yêu cầu tra cứu danh sách chỉ đọc dữ liệu tại máy nhận. Giới hạn phục vụ là 64 kết nối và 6 yêu cầu gateway đồng thời. Khi đầy, hệ thống trả HTTP 503 kèm `Retry-After` trước khi đọc thân yêu cầu. Trong cửa sổ quan sát, Linux ghi tối đa 40 luồng và 66 mô tả tệp. Nhật ký sự cố và tải vận hành hiện tại khác nhau, nên không suy ra hệ số tăng tốc từ hai thời điểm này.

- **Đồng bộ lại 300 bản ghi không đổi** trên 5 cặp, dữ liệu 736.372 byte. Trung vị từ 308,52 xuống 11,06 ms, nhanh 27,9 lần trên tác vụ này. Lần nạp đầu từ 309,56 lên 322,83 ms. Nội dung, timestamp và WAL được đối chiếu trong từng lần lặp.
- **Luồng SSE** có 64 mẫu mỗi bên, cùng nội dung 1.543.694 byte. Trung vị từ 28,628 xuống 6,308 ms. Trung vị đỉnh cấp phát Python từ 5668608 xuống 3096209 byte.
- **Dọn quan hệ giữa các tệp thường được sửa cùng nhau** trong thử nghiệm SQLite trên Linux với 24.000 mục và 8.000 liên kết. Trung vị từ 215,67 xuống 89,45 ms. Đỉnh cấp phát Python từ 9264125 xuống 5403 byte. Hai bên cho cùng mã băm kết quả.

## Bản phát hành và cách kiểm lại

Bản chạy `infra_verified_catalog_20261215_v62e` có điểm quay về `infra_verified_catalog_20261215_v61f`. Windows có 741 tệp, gồm 13 tệp riêng của máy. Linux có 744 tệp, gồm 11 tệp riêng. Hai máy giữ cùng mã nguồn chung và cùng danh mục 6 công cụ MCP. Các gói triển khai có mã băm khác nhau vì phần riêng từng máy. Sau khi đồng bộ mã, mỗi daemon vẫn giữ PID, thời điểm khởi tạo và biên nhận của lần kích hoạt.

- Git `b5571ceb3f1dd353549080f8f844c86783bbaad1`, cây `chimera_tp` là `293944e36a7b21c44b05100b97b55fd12355780e`.
- Gói chung có 366 tệp Python, SHA-256 `f6f01785c4b0206d4a18259581cabd106fe8dea32e193ecb43c2c154c6d3475b`.
- Gói Windows có SHA-256 `0affe2f9b59d786ac83778e05c0f384045e35a583b614227c12a0988055aed27`. Gói Linux có SHA-256 `9d2a66894211c1ad236c7430a70d0d41c733270c13491cc8542686dd4bf2bbd8`.
- Hai lần `python -B -m pip wheel --disable-pip-version-check --no-deps --wheel-dir <out> <source>` trên hai bản xuất Git đều trả mã 0. Cả hai wheel có SHA-256 `a8cef6da1ce7b7628600eb9c2a91e0e59130734093e73cd7dc2e3572f9105610`. Đã kiểm 375 mục và biên dịch 367 tệp Python trong wheel.
- Windows, bộ chung có 1706 đạt, 26 bỏ qua và 213 kiểm tra con. Bộ theo máy có 1722 đạt, 26 bỏ qua và 213 kiểm tra con.
- Linux, bộ chung có 1316 đạt, 10 bỏ qua và 139 kiểm tra con. Bộ theo máy có 1320 đạt, 10 bỏ qua và 139 kiểm tra con.
- Chạy lint, biên dịch và pytest qua Chimera với `cache_hit=false` mất 69,53 giây. Ba bước đều trả mã 0, pytest có 582 đạt và 1 bỏ qua. Các nhóm có giao nhau nên không cộng dồn thành tổng test độc lập.

Từ thư mục gốc ở commit báo cáo, chạy các lệnh sau với Python bật assertion.

```console
python -B -X utf8 scripts/verify_scope_report.py
python -B -m pytest -q -p no:cacheprovider tests/test_scope_report.py tests/test_fact_evidence.py tests/test_process_memory.py
```

Trình kiểm chứng tính lại các phân vị, đối chiếu nhật ký khởi động, chuỗi worker, PID, kết quả test, thứ tự A/B và 301 điểm của mỗi bộ đo. Lệnh mặc định trả mã 0 khi dữ liệu khớp và liệt kê riêng từng mục tiêu. Chạy `python -B -X utf8 scripts/verify_scope_report.py --require-targets` để yêu cầu đạt tất cả các ngưỡng. Với bộ đo này lệnh nghiêm ngặt trả mã 2. Lệnh kiểm cả những lần đo ban đầu có P95 vượt 3 giây và lượt khôi phục vượt 5 giây. SHA-256 của phần bằng chứng theo JSON chuẩn hóa do trình kiểm chứng tạo là `5806d5862657e22e677da75e7af82413e47562f30a8f90ea159e77be9d0cddeb`. Đây là kiểm tra nhất quán ngoại tuyến. Muốn đo lại trực tiếp trên máy đang chạy, dùng các chương trình trong `scripts/measure_dotnet_live.py`, `scripts/measure_web_live.py`, `scripts/measure_source_rewrites.py` và `scripts/measure_scope_residency.py` với đúng phiên bản và các đường dẫn đầu ra mới. Lệnh `measure_dotnet_live.py --resume` là phép đo riêng 4 lượt sửa, còn chuỗi 8 phiên ở trên lưu theo từng giao dịch trong `evidence.foreground`.

Ưu tiên kỹ thuật tiếp theo là đo riêng thời gian tạo compiler, nạp tham chiếu và biên dịch `Core` ở các lần khôi phục chậm. Cần đối chiếu cả đường gọi trực tiếp và đường agent trong cùng mức tải, đồng thời giữ nguyên các ca từ chối lỗi gián tiếp, lỗi cùng timestamp và thiếu kết quả test.
