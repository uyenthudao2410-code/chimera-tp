# CHIMERA-TP 18.2.0 · Vận hành Ouroboros và chọn ngữ cảnh

Giao diện dòng lệnh `chimera.ouroboros.v1` đã được đóng gói cho Windows x64. Dùng `status` để xem năng lực của bản cài. Dùng `colab status` khi cần kiểm tra phiên đăng nhập Google và số dư. Hai lệnh này không xin cấp GPU.

[Biên bản nghiệm thu](reports/CHIMERA_18_2.md) · [Mô tả bảy nhánh](reports/CHIMERA_OUROBOROS_2026-12-27.md) · [Mã nguồn](../chimera_tp/platform/frontier/ouroboros/)

## Chạy bản đã cài song song

Mở PowerShell từ gốc repo. Biến `$cli` bên dưới trỏ vào bản đã cài tách khỏi daemon. Không cần thay biến PATH của Windows. Tệp `--output` luôn phải là tên mới trong một thư mục có sẵn.

```powershell
$base = Join-Path $PWD "dist/ouroboros-18.2.0"
$cli = Join-Path $base "runtime/Scripts/chimera-tp.exe"
$python = Join-Path $base "runtime/Scripts/python.exe"
& $cli ouroboros status
& $cli ouroboros colab status
& $cli ouroboros policy
& $cli ouroboros bench --repeats 7
```

Trên máy khác dùng Python 3.11 trở lên, tạo môi trường rồi cài wheel và các thư viện cần cho thí nghiệm. Khi cài từ mã nguồn, extra `ouroboros` cung cấp NumPy và PyNaCl. Dùng thêm `ouroboros-qr` cho ảnh QR, `ouroboros-model` cho các thư viện mô hình. Mã nguồn LastKV vẫn dùng checkout riêng đã ghim. Trên máy nghiệm thu đã kiểm tra với NumPy 1.26.4 và PyNaCl 1.6.2.

```powershell
$envdir = Join-Path $env:TEMP ("ouro-" + [guid]::NewGuid().ToString("N"))
uv venv --python 3.11 $envdir
$python = Join-Path $envdir "Scripts/python.exe"
$cli = Join-Path $envdir "Scripts/chimera-tp.exe"
$wheel = Join-Path $base "release/chimera_tp-18.2.0-py3-none-win_amd64.whl"
uv pip install --python $python $wheel "numpy==1.26.4" "PyNaCl==1.6.2"
& $cli ouroboros status
```

Các lệnh `status`, `policy`, `seal`, `attend`, `feedback`, `bench`, `shadow`, `verify`, `upstream`, `quality` và `colab` đều có `--help`. Mã thoát 0 báo hoàn thành, 1 báo kết quả âm hoặc công việc bị hoãn, 2 báo lỗi tham số hoặc lỗi được CLI xử lý. Xem trường `error` và `state` trước khi chạy lại. `stage` trong `status` phản ánh mức sẵn sàng của nhóm thí nghiệm tự động. Gói đã cài có `package_version` riêng.

## Chọn ngữ cảnh qua MCP

Gọi `chimera_hive_cortex` trên nút có bản sao repo. Truyền đường dẫn tuyệt đối của nút đó vào `repo`. Ví dụ dưới đây chạy từ một checkout trên Linux.

```json
{
  "repo": "/srv/project",
  "action": "agent_cycle",
  "goal": "inspect",
  "intent": "refine_context",
  "conversation_id": "example-a",
  "changed_files": [
    "chimera_tp/platform/frontier/ouroboros/policy.py",
    "chimera_tp/platform/frontier/ouroboros/fleet.py",
    "chimera_tp/platform/frontier/ouroboros/shadow.py",
    "chimera_tp/platform/frontier/ouroboros/lastpage.py"
  ],
  "test_limit": 24,
  "rounds": 2
}
```

Xem `evidence.context_harness`. Các trường `baseline` và `composed` đếm đường phụ thuộc có đủ đoạn đầu tệp. Chúng không đo tỷ lệ sửa lỗi. Chỉ lượt được chọn mới đọc tệp, tối đa bốn đoạn, mỗi đoạn tối đa 12 dòng và 420 ký tự. Bỏ `intent` để dùng thứ tự gốc. Chỉ dùng `previous` để tiếp nối đúng công việc đang làm.

Khi ENDO báo `pressure`, tác vụ dùng một phương án, bỏ tìm kiếm bổ sung và không học. Khi vòng ENDO không đọc được, `routing=unavailable` giữ ngân sách tĩnh do người gọi đặt. Với tối đa 24 đường, bộ chọn có thể thử tới 255 tập tệp bổ sung trên đồ thị đã nạp. Đồ thị lớn hơn dùng cách chọn lần lượt. Mục tiêu là giữ đường đã có, giữ tệp ưu tiên và chỉ đổi khi tăng số đường hoàn chỉnh.

Dùng `goal=verify` trong môi trường có quyền kiểm thử. Trên Linux vẫn cần suất chạy được `peer_guard` xác nhận. Chỉ kết quả mới, ổn định, đủ phạm vi, có biên nhận dùng lại được và định danh cuộc trò chuyện mới cho phép ghi kinh nghiệm. Dữ liệu này ở trong bộ nhớ tiến trình, tối đa 32 ngữ cảnh, hết hạn sau 30 phút. Kinh nghiệm thay đổi thứ tự thử, không thay đổi tập kiểm thử. Nếu thấy `partial=true`, kiểm tra cảnh báo và bổ sung phạm vi trước khi kết luận.

Để đo lại bằng Python có PyNaCl, chạy từ thư mục gốc dự án. Lệnh thứ hai xác minh biên nhận mẫu đi kèm phiên bản này. Đối với lần chạy mới, ghi riêng khóa công khai mà lệnh đo vừa in ra và dùng khóa đó để xác minh.

```powershell
python -B scripts/measure_context_harness.py --pairs 7 --output "$env:TEMP/context-$([guid]::NewGuid()).json"
python -B scripts/measure_context_harness.py --verify docs/reports/CHIMERA_18_2_r139_context.json --verify-key 9a207849a596876e31b75f06a46ff3edcba548f60897ec598b875d1a2e33511a
```

## Colab theo yêu cầu

Bản kiểm tra dùng [Google Colab CLI 0.8.1](https://pypi.org/project/google-colab-cli/0.8.1/) tách khỏi Python 3.11 của CHIMERA. Nếu máy chưa có CLI, lệnh `uv tool install --python 3.12 google-colab-cli==0.8.1` tạo môi trường riêng. Dùng `colab whoami` ở máy do bạn kiểm soát để xác nhận tài khoản Google. Không dán kết quả đăng nhập, mã OAuth hoặc tệp phiên vào báo cáo. [Tài liệu upstream](https://github.com/googlecolab/colab-cli)

Tquota được đọc qua địa chỉ loopback để đếm các mục Gemini hoặc Antigravity và đối chiếu email do CLI xác nhận. Biên nhận chỉ giữ số lượng và các cờ khớp. Với `--require-tquota`, lệnh sẽ hoãn trước khi cấp máy nếu tài khoản không khớp một mục đang bật. Khi thiếu cờ này, lệnh sử dụng tài khoản Colab đã xác thực độc lập. Không chuyển token của Gemini cho Colab, không thay tài khoản khi hết CU, quá giới hạn hoặc thiếu GPU. [Google cấm dùng nhiều tài khoản để vượt giới hạn](https://research.google.com/colaboratory/faq.html#disallowed-activities).

Hai lệnh sau sử dụng CU thực. Chạy riêng từng lệnh. Tên tệp được tạo mới để giữ lịch sử, kể cả khi việc cấp máy thất bại.

```powershell
$run = [guid]::NewGuid().ToString("N")
& $cli ouroboros colab smoke --gpu T4 --max-cu 1 --output "$env:TEMP/smoke-$run.json"
& $cli ouroboros colab quality --gpu T4 --max-cu 3.5 --output "$env:TEMP/quality-$run.json"
```

* `smoke` thử mã LastKV với mô hình nhỏ khởi tạo từ seed 39, 24 tầng và 32 token đầu vào.
* `quality` thử checkpoint [LastKV-LLM-8B-Base](https://huggingface.co/ZefanCai/LastKV-LLM-8B-Base/tree/c3c68a80a523a1bcb75f15582139bac9745069bd). T4 tải từng tầng FP16. L4 và A100 có đường chạy BF16 khi đủ VRAM. Đường BF16 chưa được nghiệm thu trên máy thật trong đợt này.
* Máy từ xa nhận mã khởi động và ba module đã đối chiếu SHA-256 là `recurrence.py`, `cloud_trial.py`, `streamed.py`. Tự tải ba tệp mã LastKV, bốn mảnh safetensors, cấu hình, chỉ mục và tokenizer khi cần. Không gửi repo, log, tệp quyết định hay tài khoản Tquota. Không gắn Google Drive.
* Khóa cục bộ ngăn hai lệnh Ouroboros cùng dùng cầu nối. Lệnh kiểm tra tài khoản rảnh, chi phí và trạng thái phiên. Mỗi lần chỉ định một GPU và một mã phiên. Lệnh dùng `colab run`, tự giải phóng khi kết thúc và chỉ thử dừng tên phiên của chính mình khi có lỗi.
* `--max-cu` đặt ngân sách giám sát trong khoảng (0, 8]. Phần mềm dùng tốc độ dự phòng lần lượt 4, 10, 16 CU/giờ cho T4, L4, A100, chừa 70 giây kết thúc và giới hạn 300 giây cho smoke hoặc 1.200 giây cho quality. Đây là các ngưỡng nội bộ. Đồng hồ Google có thể cập nhật trễ hoặc làm tròn. Chi phí thực có thể vượt mức theo dõi khi dịch vụ chậm.
* Khi gặp `assignment_timeout`, `release_unconfirmed` hay thay đổi danh tính, kiểm tra `colab sessions`, `colab usage` và `& $cli ouroboros colab status`. Đối chiếu đúng mã phiên với biên nhận. Không dừng phiên của công việc khác. Dùng cấu hình của CHIMERA khi cần truy cập tên phiên cục bộ.

```powershell
$config = Join-Path $HOME ".chimera/exile-colab/chimera_colab_sessions.json"
colab --config $config sessions
colab usage
```

## Bàn giao và quan sát A/B

Các lệnh `seal`, `feedback` và `attend` hoạt động trên thư mục riêng. [Ví dụ PowerShell đầy đủ](reports/CHIMERA_OUROBOROS_2026-12-27.md#bàn-giao-cục-bộ-giữa-các-worker) dùng quyết định và bằng chứng do người vận hành chọn. `lease` là mã tham chiếu được cấp từ bên ngoài. LKV0 có văn bản rõ. Tệp thay đổi sau khi niêm phong làm quy trình đọc từ chối bản ghi cũ.

`shadow` lấy 3–64 tệp khác nhau, tối đa 16 MiB tổng cộng. Quyết định tối đa 65.536 byte. Đường A dùng bản nội tuyến và dữ liệu nguyên bản. Đường B đọc bản chung qua mmap và dùng bộ nhớ đệm ba vùng. Mỗi cặp hoán đổi thứ tự AB, BA. Tệp và kết quả khôi phục phải khớp. Biên nhận chỉ chứa hàm băm và quan sát, ký Ed25519 bằng khóa một lần trong bộ nhớ. Ghi khóa công khai ra kênh tin cậy độc lập trước khi chuyển biên nhận. Chữ ký này kiểm tra tính toàn vẹn cho một lần đo, không chứng thực tài khoản hay danh tính tổ chức.

```powershell
$out = Join-Path $env:TEMP ("shadow-" + [guid]::NewGuid().ToString("N") + ".json")
& $cli ouroboros shadow --pairs 21 --decision docs/UNIFICATION_DOCTRINE.md --output $out `
   pyproject.toml chimera_tp/cli.py chimera_tp/platform/frontier/engine.py
& $cli ouroboros verify docs/reports/CHIMERA_18_2_r139_shadow.json `
   --verify-key b0658dc59ad4020af36f960672dcb196e9bdeb57f8b431ee8ba94df3a2451bd1
```

## Mô hình cục bộ và tích hợp

Giao diện `policy`, `attend` và hành động HTTP `ouroboros_policy` giới hạn một lượt cho mỗi chunk. Ví dụ khi `proposed_passes` là 15, cấu hình thực thi `plan.passes` vẫn là 1 và trường `replay_guard` ghi `quality_regression`. Cờ `experiment` do máy khách HTTP gửi không thay đổi giới hạn. Chỉ đường thí nghiệm có chủ đích mới thử nhiều lượt. Quyết định này dựa trên 96 câu tổng hợp của LastKV 8B.

`upstream` chạy mô hình nhỏ hoặc nhận `--checkpoint` và `--ids` của một chunk. `quality --checkpoint` chạy 96 câu trên cùng checkpoint 8B đã kiểm tra SHA-256, nạp từng tầng qua ánh xạ tệp. Cả hai cần môi trường PyTorch CUDA và `llm/src` từ [LastKV cbc0bf67](https://github.com/Zefan-Cai/LastKV/tree/cbc0bf67448540050bbf48fada0d87b25bc0ad9c). [Các bước tạo môi trường GPU](reports/CHIMERA_OUROBOROS_2026-12-27.md#powershell-từ-gốc-repo) ghi phiên bản đã dùng. Thư mục checkpoint cục bộ trong lần nghiệm thu là `dist/ouroboros-18.1.0/weights`, nằm ngoài bản cài. Cần khoảng 16,08 GB đĩa và I/O lớn theo số lượt. Việc có phần mềm ưu tiên đang giữ GPU sẽ trả `workstation_gpu_reserved`.

Khi daemon đã nạp phiên bản có Ouroboros, `POST /v1/frontier/dispatch` nhận `{"action":"ouroboros_status"}` và `{"action":"ouroboros_policy"}`. Không nhận đường dẫn tùy ý hoặc lệnh chạy tính phí qua hai hành động này. Có thể dùng `client.frontier_dispatch("ouroboros_status")` với client của CHIMERA. Khi thiếu ENDO, cơ chế dự phòng chọn một lượt. Không tự ghi vào NIXL của máy.

Bản CLI trong `dist/ouroboros-18.2.0/runtime` độc lập với daemon. Để hoàn tác daemon, dùng ReleaseConductor xác minh và chọn lại epoch đã ghi ở `rollback_epoch` trên từng nút, chạy watcher rồi đối chiếu beacon và biên nhận. Giữ các biên nhận ngoài thư mục tạm nếu cần so sánh về sau.
