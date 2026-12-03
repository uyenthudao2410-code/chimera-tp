# CHIMERA-TALA — kết quả triển khai và nghiệm thu ngày 03/12/2026

CHIMERA-TP 18.0.0 có bảy hạng mục TALA ở cấp **Lab**, truy cập qua tám action của Frontier. Trong lần đo trên GTX 1650 4 GiB, cache sống giảm **11,93 lần**. Trong phiên tổng hợp 15 vòng, lịch sử gửi ở vòng cuối giảm **11,75 lần**. Quyết định vận hành là giữ CPU làm mặc định. Cả bốn kích thước lô đã đo đều cho thời gian đầu-cuối trên CPU thấp hơn GPU. Thay đổi nằm trong working tree. Các phiên bản đang phục vụ trên hai máy tiếp tục dùng release riêng của chúng.

## Nguồn và cách diễn giải

Bản ghi đề xuất xuất phát từ bài đăng của OLDPANN. Đối chiếu dùng bài của Dehong Zheng và cộng sự, arXiv:2611.39694v1, cùng mã nguồn ở commit `78c96fcae40deaa9aa8009b86302e8647f457f2e`. Cấu hình chuẩn có 18 lớp vật lý, bốn vòng, hidden size 1.152, Base rộng 704, Stage rộng 176 cho mỗi lần thực thi và 32 chiều khóa vị trí cho mỗi lớp. RoPE áp lên phần vị trí riêng. Mỗi lớp giải mã Base và Stage, cộng phần nội dung, nối khóa vị trí rồi dùng một softmax nhân quả. Nguồn công bố kết quả RULER-NIAH 4K tăng từ 73,81% lên 80,74% sau huấn luyện 20 tỷ token. Các thử nghiệm dưới đây dùng dữ liệu tổng hợp và phép đo riêng của CHIMERA. [Bài báo](https://arxiv.org/abs/2611.39694v1) · [Mã và bảng kết quả của tác giả](https://github.com/ddshif/TALA/tree/78c96fcae40deaa9aa8009b86302e8647f457f2e) · [Bài đăng nguồn](https://x.com/OLDPANN/status/2128069586029551683)

## Ngữ cảnh, kho gốc và ký ức

**TALA-SPINE** đóng băng các khối ban đầu bằng bộ biên dịch prefix của Frontier. Các lần sửa tiếp theo nối vào đuôi theo thứ tự giao dịch. Một khung mang SHA-256 gốc, SHA-256 đích, thế hệ và thay đổi theo offset byte, tối đa 250 byte. Phần chèn lớn được lưu thành vật thể riêng. API trả cả số byte ngoài khung. Bài thử dùng cùng một file nguồn tổng hợp qua 15 bản sửa và tokenizer `cl100k_base`. Tại vòng 15, lịch sử lưu toàn văn có 83.515 token, lịch sử dùng Stage có 7.109 token. Prefix bị sửa 0 lần. Cả hai nhánh đều giữ được ràng buộc đầu tiên. Thí nghiệm chưa đo tỷ lệ cache hit của nhà cung cấp hoặc chất lượng trả lời của một coding agent. [Biên nhận hệ thống](../../tasks/tala_systems_verified_20261203.json)

**TALA-BASE-ROM** lưu vật thể theo SHA-256 trên SQLite/WAL, đặt page cache 1.024 KiB. Sau 500 vòng, mỗi vòng cập nhật 20 thực thể, truy vấn theo thứ tự hoán vị trả đúng **10.000/10.000** bản gốc. Độ trễ đọc cộng kiểm digest là 26,2 µs ở p50, 51,2 µs ở p95 và 272,7 µs ở mẫu chậm nhất của lượt nghiệm thu cuối. RSS nóng tăng 544.768 byte so với trước bài thử. Một lần chạy độc lập trước đó tăng 1.273.856 byte. Phạm vi là phần RSS tăng thêm trong tiến trình benchmark Windows. [Lượt nghiệm thu](../../tasks/tala_systems_verified_20261203.json) · [Lượt đo trước](../../tasks/tala_systems_20261203.json)

**TALA-MNEMOSYNE** giữ văn bản bằng chứng nguyên vẹn, tách các diễn giải theo nhánh và epoch. Có thể neo có chọn lọc nội dung đã được Mnemosyne lọc của một bản ghi cũ trong cùng workspace. Trên 20 bản diễn giải, hệ thống phát hiện 5/5 mâu thuẫn được cài, không có dương tính giả và bằng chứng gốc thay đổi 0 lần. Đối chiếu này dựa vào giá trị và kiểu của trường đã khai báo. Trường mới mang trạng thái chưa xác minh. Kết quả không định lượng khả năng hiểu mâu thuẫn trong văn bản tự do. [Biên nhận 20 diễn giải](../../tasks/tala_systems_verified_20261203.json) · [Kiểm thử dữ liệu cũ, xung đột và rollback](../../tests/test_tala_frontier.py)

## Bàn giao trạng thái

**Stage Telepathy** dùng IBLT của Crystal Exchange để tìm vật thể còn thiếu, sau đó khôi phục Stage theo manifest do phía nhận tin cậy. Trong lượt Windows → `svhome` qua SSH, và lượt riêng qua WSL Ubuntu, ảnh chụp vòng 3 dài 32.776 byte. Khi đã có Base, yêu cầu cộng phản hồi là **537 byte**, so với **43.853 byte** khi gửi toàn văn qua cùng cách đóng gói. Mức giảm **81,66 lần** tính JSON, base64 và newline hai chiều. Phần Stage nhị phân là 95 byte. Số đo nằm ở tầng ứng dụng, chưa bao gồm SSH/TCP. Lượt đồng bộ lạnh tốn 60.182 byte, cộng Stage đầu thành 60.719 byte. Mã thử chuyển tạm và việc cấp máy được ghi riêng. [Biên nhận svhome](../../tasks/tala_svhome_20261203.json) · [Biên nhận WSL](../../tasks/tala_wsl_20261203.json)

Trong chuỗi ba máy, `svhome` nhận, xác minh và xuất lại Stage. Bộ điều phối Windows chuyển nguyên gói đó sang Colab CPU. Colab dựng Base từ seed tổng hợp đã thống nhất và kiểm tra kết quả với một ảnh chụp toàn văn tạo độc lập. SHA-256 trên cả ba điểm là `1a3833cb9fadc011ca5af05dccbe72666e3cd50d7df36b9a51da885b2a39b2a0`. Kết quả 81,66 lần ở trên thuộc phép đo bàn giao ảnh chụp byte. [Gói svhome xuất ra](../../tasks/tala_svhome_forward_20261203.json) · [Kết quả nút thứ ba](../../tasks/tala_colab_handoff_20261203.json)

**Checkpoint nơ-ron** được đo riêng. Với mô hình 445.937.312 tham số và sáu token trên GTX, tiếp tục từ cuối vòng 3 cho đúng đầu ra vòng 4 của đường chạy liên tục, sai lệch tuyệt đối cực đại bằng 0. Bên nhận đã có 19 vật thể Base/khóa vị trí, tổng 15.360 byte. Vẫn cần 13.824 byte hidden state đầu vào vòng tiếp, nén còn 12.746 byte, và một manifest 1.762 byte. Cache token Base tái sử dụng được cả 5/5 token phân biệt sau hoán vị. Tính từng token ở FP16 tạo sai lệch cực đại 0,015625 so với chiếu cả lô. Tái sử dụng theo token là tuỳ chọn. Đường mặc định dùng cách chiếu cả lô đã hiệu chuẩn. Bài CPU mô hình nhỏ chạy 16 vòng và tái tạo chính xác 13 vòng còn lại sau checkpoint. Cả hai kiểm tra đều từ chối checkpoint có thứ tự token khác. [GTX, 4 vòng](../../tasks/tala_neural_resume_20261203.json) · [CPU, 16 vòng](../../tasks/tala_depth16_20261203.json)

## Tìm kiếm đại số và phần cứng

**TALA-GÖDEL** dùng một biểu thức gốc cùng chuỗi phép viết lại có thể phát lại và xác thực HMAC. Giới hạn bốn nhánh và 64 ứng viên cho cả hai cấu hình. Một vòng xét được 10 ứng viên, hạ chi phí biểu thức từ 23 xuống 19. Bốn vòng xét 64 ứng viên, ghép ba phép viết lại để đạt 13. Cả hai kiểm 243 bộ đầu vào và tạo 0 worktree. Lần tìm bốn vòng tốn trung bình 1,465 ms CPU và 55.884 byte Python được theo dõi ở đỉnh. Lần một vòng tốn 0,244 ms và 41.470 byte. Cùng trần ứng viên vẫn dẫn đến chi phí tìm kiếm thực tế khác nhau. Các số 23, 19 và 13 là trọng số của phép toán trong IR. [Biên nhận A/B và chuỗi phép viết lại](../../tasks/tala_systems_verified_20261203.json)

Phép đối chứng tiếp theo cấp cùng **500 ms CPU và 64 MiB RSS** cho từng cấu hình. Mỗi lượt dùng một tiến trình Windows mới, cùng biểu thức gốc và cùng bộ luật. Chỉ tính những kết quả đã phát lại và kiểm tra xong trong cửa sổ CPU. Chạy theo cả hai thứ tự, một vòng đều đạt chi phí tốt nhất 19, bốn vòng đều đạt 13. RSS đỉnh cao nhất của cả bốn tiến trình là 27,17 MiB. Kết quả này áp dụng cho biểu thức đã thử. [Biên nhận đối chứng cùng ngân sách](../../tasks/tala_godel_budget_20261203.json) · [Mã phép đo](../../benchmarks/benchmark_tala_godel_budget.py)

**MatAbsorb** có nhân AVX-512 và PTX `dp4a.s32.s32`, cộng dồn rộng để giữ đúng dấu và tránh tràn. Dùng đối chứng ma trận INT64 độc lập trên bốn lô. Lô lớn nhất có 2.048 hàng, 64 chiều latent và 32 truy vấn. Lần upload đầu 139.264 byte, sau đó mỗi lô cùng bank cần 8.192 byte qua PCIe. P50 đầu-cuối là 81,40 ms trên CPU và 174,75 ms trên GPU ở lô đó. Cũng với lô này, phép tính NumPy hấp thụ decoder vào query tốn 12,28 ms so với 29,33 ms khi dựng keys trước. Mỗi phép đo có 5 mẫu sau lần làm nóng. Chưa quan sát được giao điểm có lợi cho GPU. Sau khoảng 2,08 s nhàn rỗi, lease của worker hết hạn và biên nhận ghi 0,0 MiB VRAM giữ lại. Khi giữ cờ ưu tiên Windows thật, worker số học và worker mô hình đều nhường 10/10 yêu cầu. Phép thử giữ cờ ưu tiên chưa phải đo tốc độ dựng bản vẽ trong AutoCAD. [Biên nhận CPU/GPU, tải PCIe và lease](../../tasks/tala_silicon_20261203.json)

## Mô hình và ngân sách Colab

**TALA-CEREBELLUM** dùng kiến trúc chuẩn với 445.937.312 tham số nền cố định. Việc huấn luyện chỉ điều chỉnh 4.612 tham số của đầu phân loại cho bốn tác vụ tổng hợp. Teacher là quy tắc sinh nhãn và phân phối mềm. Đã dùng 192 ví dụ huấn luyện, 128 ví dụ hiệu chuẩn và tập riêng để kiểm thử. Bản đầu phát hiện PyTorch trên Colab và Windows sinh trọng số khác nhau từ cùng seed. Bản cuối dùng bộ khởi tạo PCG64 có thể tái lập, đối chiếu SHA-256 toàn bộ trọng số nền ở hai máy. Checkpoint đầu phân loại tải về có SHA-256 `e01904d89eaf2498f11ea723081615a79f87b5922993500e50774a4344f2bf45`. [Biên nhận T4 cuối](../../tasks/tala_colab_portable_20261203.json) · [Checkpoint dùng được trên GTX](../../tasks/tala_portable_head_20261203.json)

Trên GTX 1650 4 GiB, đã chấp nhận 59/64 ví dụ, sai 3 trong 59 và từ chối 5. Trong 49 lệnh cơ học, 42 lệnh dừng ở vòng đầu (**85,7%**). Độ trễ trong worker đã nạp trọng số là 130,38 ms p50 và 471,86 ms p95, vượt mục tiêu 10 ms. PyTorch ghi đỉnh cấp phát 871,57 MiB với FP16 ở độ dài sáu token. Đo trực tiếp tensor cache của hai mô hình ở tám token cho 223.232 byte TALA so với 2.663.424 byte vanilla. Tương ứng **27.904** và **332.928 byte/token**. Với 65.536 token, công thức cho **1.744 MiB** riêng cache TALA. Đây là ngoại suy kích thước, chưa chạy suy luận 65.536 token. [Phép đo mô hình](../../tasks/tala_gtx1650_trial_20261203.json) · [Phép đo cache thật](../../tasks/tala_gtx1650_cache_20261203.json)

**INT4** đã chạy riêng trên GTX 1650. Các ma trận chiếu dùng trọng số 4 bit theo nhóm 64, mỗi nhóm có một hệ số FP16. Embedding dùng chung và kích hoạt giữ FP16. Tensor mô hình chiếm **307,43 MiB**, đỉnh PyTorch cấp phát **336,31 MiB** ở sáu token. Đầu phân loại được huấn luyện và hiệu chuẩn lại cục bộ với cùng bộ sinh dữ liệu tổng hợp. Ở 64 ca giữ lại, cấu hình này chấp nhận 55, sai 2, từ chối 9. Có 34/49 lệnh cơ học dừng ở vòng đầu (69,4%). Độ trễ p50 là 131,87 ms, p95 là 514,65 ms. Kích thước trọng số đã đạt khoảng 250–450 MiB đề xuất. Cache và các tensor trung gian vẫn tăng theo chiều dài chuỗi. Quá trình tạo backbone tham chiếu trên CPU trước khi đóng gói INT4 vẫn cần vượt ngân sách 512 MiB của guest trên `svhome`. [Phép đo INT4](../../tasks/tala_gtx1650_int4_20261203.json) · [Đầu phân loại đã hiệu chuẩn cho INT4](../../tasks/tala_int4_head_20261203.json)

Hạn mức cho toàn bộ công việc là 1 CU, dữ liệu tổng hợp. Hai phiên T4 và một phiên CPU đều đã đóng. Đồng hồ tài khoản trước/sau các phiên hiển thị 348,92 CU, độ phân giải 0,01 CU. Chênh lệch hiển thị là 0,00 CU. Con số đó chưa xác nhận hóa đơn cuối cùng bằng 0. Linux `svhome` đã tiếp nhận trạng thái qua peer guard. Cấu hình thực thi ở đó cho 512 MiB mỗi guest và Python hệ thống chưa có PyTorch. Chỉ trọng số FP16 của cấu hình chuẩn đã cần 850,56 MiB. Lộ trình thử nghiệm đã dùng INT4 và FP16. Chưa có số đo FP8 hoặc suy luận toàn mô hình trên svhome. Vì vậy đường suy luận của mô hình 445,9M được xác nhận trên T4 và GTX 1650. [Phiên T4 đầu](../../tasks/tala_colab_trial_20261203.json) · [Phiên T4 cuối](../../tasks/tala_colab_portable_20261203.json) · [Phiên CPU](../../tasks/tala_colab_handoff_20261203.json)

## Đóng gói và kiểm chứng đường chạy

Gói Windows được tạo bằng `uv build --wheel --out-dir dist/tala_lab_20261203`, mã thoát 0. Wheel dài 2.219.573 byte, SHA-256 `93664e05266e9bd5e4d04312b424c6896e0dd2cbd38c7f0ca93aacbbbd5f8ae8`. Kiểm tra CRC của toàn gói và so sánh từng byte các module TALA cùng DLL đã qua. Trong bản cài biệt lập từ wheel cuối, AVX-512 trả đúng −3.185. Worker CUDA lưu checkpoint ở vòng 3, thoát, rồi worker mới đọc checkpoint và trả nhãn `read` ở vòng 4. Sidecar Windows build bằng Visual Studio 2022, Linux x86-64 build bằng Zig 0.14.1, cả hai trả mã 0. Trên WSL Ubuntu, phép thử native AVX-512 cũng trả −3.185. [Wheel Windows x64](../../dist/tala_lab_20261203/chimera_tp-18.0.0-py3-none-win_amd64.whl) · [Biên nhận chạy từ bản cài](../../tasks/tala_installed_wheel_20261203.json)

Một daemon loopback riêng đã phục vụ đủ tám action qua HTTP. RSS của tiến trình cha tăng từ 42,29 lên 45,79 MiB, đỉnh lấy mẫu 48,41 MiB. PyTorch nằm trong worker đã thoát sau khi trả kết quả. Một yêu cầu GTX qua worker mới tốn 22,05 giây đầu-cuối, gồm khởi động, tạo mô hình, đọc checkpoint và suy luận. Đây là phép thử cục bộ. Đối chiếu ABI của dịch vụ đang phục vụ ở cổng 9780 cho thấy bản đó chưa công bố các action TALA. [Biên nhận HTTP và RSS](../../tasks/tala_daemon_20261203.json)

## Kiểm thử hồi quy

Lượt nghiệm thu cuối chạy đủ **16 ca TALA** và bài rà phụ thuộc của bộ đóng gói. Cả **17 ca đạt**, mã thoát 0. Bài rà từng phát hiện import mô hình bị coi là bắt buộc. Sau khi sửa, đường chạy nền dùng được với thư viện chuẩn, còn worker mô hình nạp các phụ thuộc tùy chọn khi cần. [Bộ kiểm thử TALA](../../tests/test_tala_frontier.py) · [Lớp nạp phụ thuộc mô hình](../../chimera_tp/platform/frontier/tala_optional.py)

Lượt toàn kho trước bản sửa ghi nhận **809 ca đạt, 33 thất bại, 48 bỏ qua**, cộng 346 subtest đạt, mã thoát 1. Sau sửa, đã chạy lại đúng 33 mã ca trên HEAD đối chứng `4e5f505cfc9443624ff4b2354d88e5393d2a0f5f` và trên bản bàn giao. Hai bên cùng đạt 19 ca và cùng thất bại ở 14 mã ca còn lại. Đối chiếu trực tiếp ba tệp JUnit xác nhận danh sách và từng SHA-256. Kết quả sau sửa bao phủ nhóm 33 ca đã chọn và bộ nghiệm thu TALA. [Biên nhận hồi quy và danh sách mã ca](../../tasks/tala_regression_20261203.json)

## Chạy lại trong checkout

Các action `tala_spine`, `tala_object`, `tala_facts`, `tala_exchange`, `tala_search`, `tala_scores`, `tala_cache_budget` và `tala_infer` đi qua `POST /v1/frontier/dispatch`. Ví dụ sau chạy trong checkout mới và dùng được ngay với Python chuẩn.

```powershell
python -c "from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine as F; print(F().dispatch('tala_cache_budget', tokens=8))"
python -m pytest -q tests/test_tala_frontier.py
python benchmarks/benchmark_tala.py
python benchmarks/benchmark_tala_godel_budget.py
```

Benchmark token cần `tiktoken` và `psutil`. Thử phần mô hình cần checkout công khai đúng commit ở trên, Python có NumPy và PyTorch từ 2.5 với backend thích hợp. Các script dưới đây nhận đường dẫn checkout đó. Dùng CUDA trên Windows khi workstation rảnh.

```powershell
$talaSource = Join-Path $env:TEMP "ddshif-tala-78c96fc"
git clone --no-checkout https://github.com/ddshif/TALA.git $talaSource
git -C $talaSource checkout --detach 78c96fcae40deaa9aa8009b86302e8647f457f2e
python scripts/tala_model_lab.py --upstream $talaSource --profile paper --device cuda --checkpoint tasks/tala_portable_head_20261203.json
python scripts/tala_model_lab.py --upstream $talaSource --profile paper --device cuda --checkpoint tasks/tala_int4_head_20261203.json
python scripts/tala_cache_trial.py --upstream $talaSource --device cuda
python scripts/tala_resume_trial.py --upstream $talaSource --profile paper --device cuda
python scripts/tala_peer_trial.py svhome
```

Để dùng qua HTTP, đặt `CHIMERA_TALA_PYTHON` tới Python worker, `CHIMERA_TALA_UPSTREAM` tới checkout và `CHIMERA_TALA_HEAD` tới file checkpoint. `CHIMERA_TALA_ROM` là đường dẫn tùy chọn cho token Base và checkpoint. `pause_after` trả digest checkpoint, `resume_sha256` kiểm manifest và tiếp tục với cùng dãy token. Thời gian nạp model trong worker mới được tính riêng với độ trễ quyết định trong worker. [Bộ xử lý Frontier](../../chimera_tp/platform/frontier/tala_lab.py) · [Worker mô hình](../../chimera_tp/platform/frontier/tala_inference.py) · [Các kiểm tra độc lập](../../tests/test_tala_frontier.py)

---

## Nâng cấp v2 & Tích hợp vào hệ thống CHIMERA chính (03/12/2026 — `shadow_ready`)

Sau kiểm toán pháp y bản Lab ban đầu, toàn bộ 4 nút thắt kiến trúc đã được gỡ và hợp nhất thẳng vào lõi CHIMERA chính (`auto_activated=False`, nạp trễ `0 B` boot RSS, bảo toàn đúng 6 MCP Eager Super-Tools):

1. **Gỡ cổ chai Python/JSON của `MatAbsorb` ([kernels.c](../../native/axiom_numeric/kernels.c), [tala_silicon.py](../../chimera_tp/platform/frontier/tala_silicon.py), [cuda_worker.py](../../chimera_tp/platform/cuda_worker.py), [cuda_worker_client.py](../../chimera_tp/platform/cuda_worker_client.py), [tala_ptx.py](../../chimera_tp/platform/frontier/tala_ptx.py)):**
   - Thêm nhân C theo lô `ax_tala_scores_batch`, `ax_tala_project`, `ax_tala_dot_batch`, `ax_tala_pack_digits` có cả nhánh `AVX-512` (cộng dồn trực tiếp 64-bit) lẫn `AVX2` (tăng tốc cả `svhome`), và thêm đường ống nhị phân `tala_scores_bin` kèm đăng ký `bank_id` resident trên VRAM (không `json.dumps` lại bank khi `bank_hit=true`).
   - Kết quả đo thực trên lô lớn nhất `2.048 × 64 × 64 × 32` ([Biên nhận v2](../../tasks/tala_silicon_v2_20261203.json)):
     - **`cpu_packed` (`AVX-512` C theo lô):** giảm **`81,40 → 0,6559 ms`** (**nhanh 124,1×**, vượt `absorbed_numpy` `5,46 ms` tới **8,33×** và vượt `materialized_numpy` `16,91 ms` **25,8×**).
     - **`gpu_packed` (`dp4a_bin` nhị phân):** giảm **`174,75 → 2,5817 ms`** (**nhanh 67,7×**, bản thân kernel `0,2777 ms`, `bank_hit=true`, chỉ truyền `8.192 B` query digits, nhả VRAM `0,0 MiB` sau `2,17 s`, nhường AutoCAD `10/10`).
     - Kết luận định tuyến CPU mặc định nay đứng trên giới hạn vật lý thật (`0,656 ms` AVX-512 so với `2,582 ms` IPC+PCIe GPU ở 65.536 điểm số).
2. **`TALA-SPINE` multi-hunk neo theo dòng ([tala_delta.py](../../chimera_tp/platform/frontier/tala_delta.py), [tala_spine.py](../../chimera_tp/platform/frontier/tala_spine.py)):**
   - Bổ sung định dạng khung `TA2I`/`TA2R` không mất mát cho các lần sửa đa vùng (giữ tương thích 100% khung `TA1`) và xuất trường `hunks` kèm `line_start` đọc trực tiếp được bởi LLM.
   - Trên bài sửa đồng thời dòng 5 và dòng 380 của tệp 400 dòng qua 15 vòng: `15/15` vòng đóng gói `multi_hunk`, giảm `64.090 → 6.991` token (**9,17×**; bài đơn vùng `12,47×`, `0` lần sửa prefix). [Biên nhận hệ thống v2](../../tasks/tala_systems_v2_20261203.json)
3. **`TALA-MNEMOSYNE` chu trình `GraphSheaf` thật & `TALA-GÖDEL` lai ghép + `ConcolicProver` ([tala_memory.py](../../chimera_tp/platform/frontier/tala_memory.py), [tala_godel.py](../../chimera_tp/platform/frontier/tala_godel.py)):**
   - `FactMemory` bổ sung `record_transition`, `audit_cycles` (chạy `GraphSheaf` đa đỉnh chứng minh `non_local_cycle_detected=true`, `h1_dimension=1`, `pairwise_conflicts=0`, `minimum_cut=["b1@1:v0->v1"]`) và `audit_mnemosyne_workspace` nối trực tiếp với `MnemosyneCortex`.
   - `tala_godel.search` bổ sung Cross-Round Stage Crossover, ức chế nhánh chết (`antibodies`), mục tiêu thật `ozaki_memory` (`17 → 13`) và cổng chứng minh tương đương E-Graph + `ConcolicProver`; đối chứng cùng ngân sách `500 ms CPU / 64 MiB RSS` giữ `13 vs 19` theo cả hai chiều ([Biên nhận Gödel v2](../../tasks/tala_godel_v2_20261203.json)).
4. **`TALA-CEREBELLUM` worker sống theo lease 2s & ngân sách `tala_swa` ([tala_cerebellum.py](../../chimera_tp/platform/frontier/tala_cerebellum.py), [tala_inference.py](../../chimera_tp/platform/frontier/tala_inference.py)):**
   - Chuyển `check_device()` ra biên vòng `r` (giảm từ 72 còn 4 lần gọi Win32/lượt) và thêm `_LeasedModelWorker` (lease 2s + parent reaper + giải phóng CUDA sạch). Trên GTX 1650 thật: độ trễ ấm giảm từ `22.047 ms` (one-shot) / `130,38 ms` (cũ) xuống **`62,0 ms` trung vị (`47,0 ms` đáy)** — nhanh **`282,5×`** so với gọi lạnh, tự thoát sau **`2,38 s`** nhàn rỗi về `0,0 MiB` VRAM ([Biên nhận worker lease](../../tasks/tala_leased_worker_gtx1650_20261203.json)).
   - Mở rộng `cache_budget` cho `tala_swa` (`window=2048` ở 65.536 token giảm từ `1.744 MiB` xuống **`209,5 MiB`**, nén **99,32×**) và cấu hình gọn `cerebellum_s` (**`56,0 MiB`** ở 65.536 token).
5. **Tích hợp vào hệ thống CHIMERA chính ([engine.py](../../chimera_tp/platform/frontier/engine.py), [substrate.py](../../chimera_tp/platform/substrate.py), [client.py](../../chimera_tp/platform/client.py), [streamable_mcp.py](../../chimera_tp/omega_spine/streamable_mcp.py)):**
   - Công bố 9 action (`PART_38_ACTIONS` gồm `tala_ab`), tuyến REST trực tiếp `GET /v1/frontier/tala/status` & `POST /v1/frontier/tala/{ab,spine,object,facts,exchange,search,scores,cache-budget,infer}`, `ChimeraClient.tala_status()` / `tala_dispatch()`, và `chimera_hive_cortex(action="tala_dispatch")` trên `StreamableMcpServer` (giữ nguyên đúng 6 MCP Eager Super-Tools).
   - Daemon loopback v2 ([Biên nhận daemon v2](../../tasks/tala_daemon_v2_20261203.json)): `lazy_at_boot=true`, `torch_in_daemon=false`, đỉnh **44,04 MiB RSS** (`46.174.208 B` < `80 MiB`).
