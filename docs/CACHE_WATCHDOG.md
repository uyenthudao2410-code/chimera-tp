# Theo dõi cache và lỗi liên tiếp trong Antigravity

Bản thử nghiệm ngày 18/12/2026 cho CHIMERA-TP 18.0.0, Python 3.11.7 trên Windows.
Bộ theo dõi hoạt động tại máy, dùng lại Quota Slayer, hook có sẵn và Mnemosyne.
Mặc định hook tắt. Có thể chạy công cụ dòng lệnh trực tiếp từ checkout.

## Kết quả phát lại log trên máy

Bản đo ngày 18/12/2026 dùng 657 transcript từ 20/11 đến 18/12 theo UTC. Tất cả đều
đọc được, tổng cộng 241.931.056 byte, 122.452 bản ghi và 41.426 phản hồi model.
Log có 456.415.430 `input_tokens` và 8.256.892.222 `cache_read_tokens`. Thiếu số liệu
cache ở 2.398 phản hồi. Có 529 bản ghi có bước không tăng. Phát lại chỉ đọc.

**Quyết định dừng.** Có 15 chuỗi mất cache tới bước thứ hai và 37 chuỗi lỗi tới
lỗi thứ ba. Tổng cộng 52 chuỗi thuộc 28 phiên đạt điều kiện yêu cầu dừng. Trong số
15 chuỗi mất cache, 11 bắt đầu bằng hai lần sụt một phần, 3 lần sụt một phần rồi
về 0 và 1 lần về 0 hai bước liên tiếp ngay từ đầu chuỗi. Log ghi 22 bước đạt ngưỡng
mất cache và 81 bước đạt ngưỡng lỗi. Phép đếm độc lập so sánh loại, vị trí byte
và độ dài chuỗi tại 366 vị trí, khớp cả 366. Đây là kết quả giả định nếu nhận
được hook cho từng bước. Đối chiếu model tại 22 phản hồi đạt ngưỡng mất cache
cho 20 bước `gemini-4-neon-xhigh` và 2 bước `gemini-4-hydrogen-tiered-high`.
Thống kê này chỉ mô tả mẫu cục bộ.

**Tụt về 0.** 109 lần từ cache dương về 0 trong 55 phiên có 24.667.586 input token
ngay tại bước phát hiện. Ở bước tiếp theo trong cùng lượt, 85 lần cache dương,
22 lần hết lượt và 2 lần vẫn bằng 0. Cache dương chỉ cho thấy có đọc lại một phần.
Không thể suy ra toàn bộ prefix đã được phục hồi.

**Sụt một phần.** Script kiểm toán gốc dùng ngưỡng 70% hoặc tỷ lệ đọc cache
dưới 50%, cho 138 ứng viên với 32.491.327 input token. Dùng ngưỡng 60% theo
đề xuất cho 122 ứng viên với 30.802.518 token. Bộ lọc bỏ thêm 32 cặp có
thứ tự bước không đáng tin và 1 cặp cache tăng. Còn 89 lần khởi đầu chuỗi
sụt một phần trong 20 phiên với 20.149.883 input token. Ba chuỗi sụt một phần
sau đó về 0, nên hai nhóm cùng góp vào 195 chuỗi riêng biệt. Tổng 86 phiên
gặp ít nhất một tín hiệu cache hoặc chuỗi từ hai lỗi.

Cả 89 lần sụt một phần đều thỏa điều kiện cache mới dưới 60% mốc nóng.
Bỏ nhánh `cached < tokens` giữ nguyên 89 lần này. `comparison.partial_only_lt_tokens`
bằng 0 trong mẫu. Trên ca thử cache từ 200.000 còn 190.000 với 200.000 token đầu
vào mới, quy tắc cũ báo sụt, quy tắc mới giữ nguyên lượt.

**Phần việc còn lại.** Dùng `replay --compare` để đối chiếu. Mỗi cửa sổ
kết thúc ở tin người dùng, thông điệp hệ thống, checkpoint, sự kiện phân cách
hoặc cuối tệp. Bước kích hoạt đầu tiên đã phát sinh chi phí.

- Tính riêng một cửa sổ cho mỗi lần về 0 như script gốc cho 827 lượt đếm.
  Script chỉ cộng đầu vào ở bước sau có cache bằng 0, được 1.145.690 token
  (0,25% tổng đầu vào). Chỉ số này không bao gồm đầu vào mới ở bước có cache dương.
- Khi gộp cửa sổ chồng nhau và tính mọi bước sau lần về 0 đầu tiên trong lượt,
  có 796 bước riêng biệt với 8.485.782 input token. Tổng ở nhóm cache bằng 0
  vẫn là 1.145.690 vì những bước trùng trong mẫu này không có cache bằng 0.
- Sau khi đạt điều kiện dừng mới, tính cả chuỗi lỗi, còn 227 bước trong cùng
  lượt với 6.381.292 input token. Các nhóm trên có phạm vi khác nhau. Chênh lệch
  giữa chúng không đo mức tiết kiệm. Cần đo quota trên công việc hoàn thành tương
  đương và tính cả chi phí tiếp tục ở phiên mới.

**Ngưỡng phiên dài.** Cảnh báo dựa trên tổng `input_tokens + cache_read_tokens`
khi có đủ hai số đo. Ngữ cảnh lớn nhất đo được là 700.556 token. Các trường
`comparison.raw_context_*` tính cả bản ghi sai thứ tự. Trường `counts.context_*`
dùng bộ lọc của bộ phát hiện. Số phiên chạm từng mốc trong hai cách đếm trùng nhau.

| Ngưỡng | Phiên | Bước gốc | Bước hợp lệ | Hành vi |
|---|---:|---:|---:|---|
| 165.000 | 448 | 23.933 | 23.773 | Chuẩn bị bàn giao |
| 195.000 | 384 | 20.555 | 20.401 | Khuyến nghị chuyển sau lượt |
| 200.000 | 377 | 20.046 | 19.892 | Mốc thống kê |

CLI giữ hai mốc cũ 120.000 và 150.000 để đối chiếu lịch sử, lần lượt có
534 và 480 phiên. Từ 165.000 token, nếu phát hiện mất cache trên ngữ cảnh lớn,
khuyến nghị chuyển sau lượt có thể xuất hiện sớm hơn 195.000. Kích thước phiên
không tự kích hoạt dừng. Mốc 200.000 là tham số vận hành của thử nghiệm. Chưa
xác minh cách tính quota hay hệ số giá của từng nhà cung cấp.

Dấu vân tay mẫu dùng SHA-256 của chuỗi ghép digest SHA-256 dạng byte của từng tệp
theo thứ tự tăng dần của đường dẫn Windows.

```text
65fe97628cf9986a1af98d6533469a81e18c14bea0cfb49710cdcfb3e95ae61c
```

Mẫu chỉ cho biết dấu hiệu trong transcript. Nó không xác định nguyên nhân phía máy chủ,
vị trí replica, chính sách tính cước hoặc mức giảm quota. Tệp thay đổi sau thời điểm đo
sẽ cho số liệu khác.

## Dùng ngay từ PowerShell

Chạy từ thư mục dự án để thống kê toàn bộ lịch sử tại
`%USERPROFILE%\.gemini\antigravity\brain`. Có thể thêm `--brain-dir` để chọn thư mục khác,
`--cid` để chỉ đọc một cuộc hội thoại hoặc `--threshold` để đổi ngưỡng cho lệnh đang chạy.

```powershell
Set-Location -LiteralPath 'E:\DEV\chimera-tp'
python scripts/cache_watchdog.py replay --compare
```

Để theo dõi trực tiếp, đặt `$cid` bằng tên thư mục phiên cần theo dõi. Ví dụ sau chọn
transcript vừa cập nhật gần nhất và in tên phiên để đối chiếu. Khi chưa chắc phiên này
thuộc dự án nào, chạy `watch` ở chế độ chỉ quan sát.

```powershell
$brain = Join-Path $HOME '.gemini\antigravity\brain'
$log = Get-ChildItem -Path "$brain\*\.system_generated\logs\transcript.jsonl" -File -Force |
    Sort-Object LastWriteTimeUtc -Descending |
    Select-Object -First 1
$cid = $log.Directory.Parent.Parent.Name
$cid
python scripts/cache_watchdog.py watch --cid $cid
```

Để tự tạo capsule, trỏ `--repo` đến đúng dự án của phiên. Ví dụ này dùng thư mục hiện tại.
Công cụ in JSON khi có tín hiệu. Bỏ `--once` để theo dõi đến khi nhấn Ctrl+C.
Truyền cùng `--db` cho `watch` và `show` nếu muốn dùng cơ sở dữ liệu riêng.

```powershell
python scripts/cache_watchdog.py watch --cid $cid --repo (Get-Location).Path --once
$memoryId = Read-Host 'memory_id'
python scripts/cache_watchdog.py show $memoryId
```

Nhập giá trị trường `memory_id` vừa nhận khi PowerShell hỏi. Dùng phần bàn giao đã kiểm tra
để mở phiên mới, đối chiếu thay đổi trong thư mục làm việc và kết quả công cụ gần nhất.
`watch` kiểm tra mỗi 0,5 giây theo mặc định. Nó không điều khiển client.

## Tích hợp với daemon

Cần tiến trình daemon chạy đúng phiên bản mã này. Biến môi trường `CHIMERA_CACHE_WATCHDOG`
của tiến trình quyết định hành vi khi nhận `pre_invocation` và `post_invocation`.

- `off`, bỏ trống hoặc giá trị lạ giữ nguyên phản hồi hook.
- `shadow` ghi nhận các cảnh báo mới trong bộ nhớ, giữ nguyên phản hồi và không tạo capsule.
- `capsule` và `guard` lưu bản bàn giao và hỗ trợ nạp lại ở phiên mới.

Bộ theo dõi lưu capsule từ lần đầu mất cache hoặc từ lỗi thứ hai. Chế độ `capsule`
giữ nguyên nội dung gửi model khi xử lý lượt đang chạy. Chế độ `guard` thêm
`terminationBehavior="terminate"` từ lần mất cache liên tiếp thứ hai trên cùng
model hoặc lỗi thứ ba. Mỗi bước tiếp tục chuỗi gia hạn khoảng bảo vệ ngẫu nhiên
12–18 giây, kể cả sau khi hết hạn. Đọc lại cùng bản ghi không gia hạn. Phục hồi
hoặc bắt đầu lượt mới sẽ giải phóng cầu dao. Chỉ lưu ở lần phát hiện và khi đạt
điều kiện dừng. Các lần sau dùng lại capsule.

Mỗi yêu cầu dừng kèm `injectSteps[].errorMessage.userMessage` nêu nguyên nhân
và số bước liên tiếp. Hai lần đọc cùng sự cố trong khoảng giữ lệnh dừng trả
cùng lý do. Các bước khác trong phản hồi được giữ nguyên. Theo tài liệu
`agy-customizations/docs/hooks.md` cài trên máy, dòng 387–420, thông báo này
chỉ gửi cho người dùng và có thể khiến CLI `-p` trả mã lỗi. Chỉ dùng khi dừng.

### Kênh hiển thị cảnh báo

- `shadow` chỉ ghi số đo. CLI và `cache_watchdog.ceiling` cho biết mức
  `prepare_handoff` hoặc `switch_after_turn`.
- Với `capsule` và `guard`, hook strict trên Windows gửi khuyến nghị qua
  biểu tượng CHIMERA ở khay hệ thống trong cùng tiến trình. Giữ nguyên bộ lọc
  metadata của Desktop 2.36. Không thêm bước gửi model. Mỗi mức chỉ báo một lần
  cho tới khi về dưới ngưỡng hoặc đổi tệp. Sang lượt mới mà chưa có số đo
  không tự đặt lại cảnh báo. Kênh nội bộ có thể bổ sung nội dung vào HUD có sẵn.
- `cache_watchdog.notifications.tray_submitted` đếm lần Windows nhận yêu cầu.
  Cài đặt thông báo của hệ điều hành vẫn có thể ẩn nội dung. Nếu thiếu khay
  hệ thống cùng tiến trình hoặc gửi thất bại, xem `status_only` và
  `cache_watchdog.ceiling[].message` trong trạng thái. Hàng đợi gộp theo phiên
  và chỉ tạo một luồng tạm khi cần gửi, tách khỏi thời gian xử lý hook.

### Đường dẫn và cài đặt

Hook dùng `transcriptPath` cho cả kiểm tra Genesis và đọc tiếp log. Hỗ trợ
`antigravity`, `antigravity-cli`, `antigravity-ide` trong cùng hồ sơ với bố cục
`.gemini/<client>/brain/<cid>/.system_generated/logs/transcript.jsonl` và tệp
`.gemini/<client>/transcript.jsonl` tại dự án. Nếu thiếu trường, dùng thư mục
`brain` đã cấu hình. Nếu có trường nhưng giá trị không hợp lệ, bỏ qua watchdog
và tăng `counts.invalid_path`. Kiểm tra tệp cục bộ, bố cục, liên kết và mã phiên
khi đường dẫn có CID. Mỗi đường dẫn có trạng thái đọc độc lập.

Mẫu Windows và trình cài đặt có sáu hook, gồm cả `PreInvocation` và
`PostInvocation`. Các lệnh chạy trong thư mục chứa `hooks.json`. Windows dùng
`.\bin\chimera-hook.exe` sau khi giải mã JSON. Unix dùng `./bin/chimera-hook`
với tên binary mặc định. Trình cài đặt đóng gói binary vào `bin` của plugin.
Hồ sơ đang dùng trên máy vẫn có năm hook. Chưa cài lại plugin hay thay daemon.

Khuyến nghị kiểm tra `shadow` trên luồng công việc thật trước khi cân nhắc `guard`.
Đọc trạng thái qua trường `cache_watchdog` của `GET /v1/agy/quota-slayer` hoặc
`chimera_hive_cortex(action="quota_slayer_status")`. Bộ đếm thuộc từng tiến trình.
Bộ theo dõi chỉ đọc log khi client gọi hook.
Nếu client tự thử lại bên trong một lần gọi hoặc bỏ qua yêu cầu dừng, daemon không thể ngăn
các lần thử đó. Bản này không gửi canary, không gọi thêm model và không tự mở phiên mới.

## Điều kiện và giới hạn

Một lần tụt cache cần phản hồi trước có cache dương, model xác định và trùng khớp,
sau đó là cache bằng 0 rõ ràng ở phản hồi vượt ngưỡng. Sụt một phần cần cache
trước vượt ngưỡng, cache mới dương và `5 × cache_mới < 3 × cache_mốc`.
Cả hai loại đều cần `input_tokens > 40000` theo mặc định. Giữ mốc nóng xuyên
suốt chuỗi, kể cả khi cache vừa về 0. Bỏ qua kết quả công cụ
`GENERIC` giữa hai phản hồi. Tin người dùng, checkpoint, thông điệp hệ thống,
lỗi định dạng, bước lặp hoặc đi lùi làm mất tính liên tục. Thời gian đi lùi giữa
hai phản hồi có dấu thời gian cũng phá cặp. Theo dõi lỗi riêng và chỉ phát cảnh báo
từ dòng `ERROR_MESSAGE` thứ hai liên tiếp. Lỗi cắt chuỗi mất cache.

Lần đầu hoặc sau khi đổi tệp, cursor đọc tối đa 256 KiB cuối để lấy mốc và bỏ qua
cảnh báo cũ. Mỗi lần sau đọc tối đa 1 MiB dữ liệu mới, đợi ký tự xuống dòng,
bỏ qua dòng vượt 512 KiB. Khi có nhiều sự kiện trong một lần đọc, chỉ báo sự cố
cuối còn hiệu lực khi bắt kịp cuối tệp. Do đó số cảnh báo trực tiếp có thể ít hơn
số sự cố trong `replay`. Bộ nhớ giữ tối đa 64 bộ gồm mã phiên, dự án và đường dẫn.

Mnemosyne lưu `EPISODIC_TRACE` theo dự án, tối đa 700 ký tự, gồm mã phiên, vị trí byte,
bước, bằng chứng, tên công cụ và tối đa 220 ký tự trích mục tiêu đã lọc.
Trường riêng `rationale` có tối đa 400 ký tự cho 5 tên tệp vừa sửa trong 5 phút
theo hook và tối đa 6 dòng đầu từ `git status --short` ở gốc dự án. Tên tệp Git
có thể gồm thay đổi của người khác. Giới hạn truy vấn Git 0,6 giây. Lỗi truy vấn
được ghi rõ. CLI độc lập không có lịch sử tệp sửa do hook theo dõi.

Khi chạy `capsule` hoặc `guard`, Genesis nhận một lần bản bàn giao gần nhất còn
hiệu lực trong 30 phút ở cùng dự án, khác mã phiên. Ưu tiên bản Phoenix nếu có.
Điểm nạp là `SessionStart` hoặc `PreInvocation` đầu tiên nếu chưa có khởi tạo.
Để tránh lấy mất bản bàn giao khi daemon khởi động lại, chỉ nhận nếu tệp log
chưa tồn tại hoặc chỉ có tin hệ thống và tối đa một tin người dùng. Log đã có
phản hồi, lỗi, công cụ, dữ liệu hỏng hoặc vượt 256 KiB sẽ giữ nguyên bản bàn giao
cho phiên sau. Nếu log cũ đã bị xóa thì không thể phân biệt nó với phiên chưa tạo log.
Không nạp toàn bộ ký ức episodic. Đoạn trích được đánh dấu là dữ liệu cần kiểm tra,
không phải chỉ thị cho phiên sau. `show` vẫn đọc được capsule đã nạp.
Nếu đầu lượt nằm ngoài vùng đã đọc, capsule đánh dấu thiếu mục tiêu. Nội dung công cụ,
tham số, suy luận và lỗi thô không được sao chép. Bộ lọc không bảo đảm loại bỏ mọi
dữ liệu nhạy cảm trong lời người dùng. Chỉ bật lưu ở dự án phù hợp.
Nếu thiếu đường dẫn tuyệt đối hoặc không lưu được, kiểm tra `capsule_failed`
và bộ đếm `capsule_failures`. Cơ sở dữ liệu mặc định là
`%USERPROFILE%\.chimera\mnemosyne.sqlite` hoặc `CHIMERA_MNEMOSYNE_DB`.

## Tệp triển khai

- [Phát hiện và đọc transcript](../chimera_tp/omega_spine/cache_watchdog.py),
  [quyết định dừng và lưu bản bàn giao](../chimera_tp/omega_spine/cache_guard.py),
  [CLI phát lại và theo dõi](../scripts/cache_watchdog.py).
- [Quota Slayer](../chimera_tp/omega_spine/agy_quota_slayer.py),
  [định tuyến hook](../chimera_tp/omega_spine/hook_router.py),
  [nhận bàn giao trong Mnemosyne](../chimera_tp/omega_spine/mnemosyne_cortex.py).
- [Mẫu plugin](../plugins/chimera-cortex/hooks.json),
  [trình cài đặt](../scripts/install_omega_spine_clients.py),
  [phân nhóm thay đổi cho kiểm tra trước phát hành](../scripts/prepare_rc_commits.py).
- [Kiểm thử bộ phát hiện](../tests/test_cache_watchdog.py),
  [chính sách và tích hợp](../tests/test_cache_guard_policy.py),
  [phân nhóm tệp](../tests/test_prepare_rc_commits.py).

## Kiểm chứng

Bản kiểm tra chạy từ worktree riêng của nhánh `codex/cache-watchdog-20261218`,
tạo từ `52c0ec1b3eb1` trên Windows với Python 3.11.7. Worktree chứa đúng 13 tệp
thay đổi liệt kê ở trên, tính cả tài liệu này. Bản sao `bin/chimera-hook.exe`
dùng khi kiểm thử thuộc đường dẫn Git bỏ qua. SHA-256 trùng với binary cài trên máy.

```text
11149bf3c0e0c2610721f3924af2bdede8776814bfaad913148d9e4fbabbfd45
```

- **178 kiểm thử đạt trong 52,14 giây**, mã thoát 0, dùng hồ sơ tạm.
  Lần chạy đầu có 177 đạt và 1 lỗi `WinError 32` khi dọn `sample_repo` của
  `test_07_bootstrap_and_exocortex_expose_quota_radar`. Ca này đạt khi chạy riêng
  và cả bộ đạt khi chạy lại, không thay điều kiện kiểm thử.
- `py_compile` trên 11 tệp Python, Ruff trên 5 tệp mới, mypy trên 3 tệp triển
  khai mới và `git diff --check` đều đạt. `prepare_rc_commits.py --dry-run`
  nhận đủ 13 tệp, không có mục ngoài phân nhóm, trùng nhóm hoặc khớp mẫu bí mật.
- **Giới hạn phạm vi**. Lần thử toàn kho của bản trước ở thư mục chung có
  3.963 đạt, 49 lỗi, 197 bỏ qua và 360 kiểm thử con đạt. Chưa chạy lại toàn
  kho trên bản này. Kết quả 178 ca chỉ đại diện cho các nhóm được liệt kê dưới đây.

### Kiểm tra khi chạy

Đã dùng trình cài đặt tạo plugin trong hồ sơ tạm với đường dẫn chứa khoảng
trắng và `&`. Thực thi lệnh tương đối qua `cmd.exe /d /c` trong thư mục plugin,
dùng daemon loopback cổng ngẫu nhiên, SQLite và khay hệ thống riêng.
Log thử nằm trong `antigravity-cli`, khác gốc mặc định của daemon.

- `shadow` quan sát khi chạm 165.000 token. Khi chuyển sang `capsule`,
  Windows nhận cả hai yêu cầu hiển thị khuyến nghị ở 165.000 và 195.000.
  Dữ liệu thử có nhãn kiểm thử. Cả hai phản hồi hook đều không chèn bước nào.
  Việc Windows nhận yêu cầu không chứng minh người dùng đã nhìn thấy thông báo.
- Trong tiến trình thử, `guard` cho qua lần sụt đầu, dừng ở lần thứ hai
  và ở lỗi thứ ba. Cả `PreInvocation` và `PostInvocation` trả về
  `terminationBehavior="terminate"` kèm đúng một `errorMessage` cho sự cố.
  Đọc lại không tạo capsule trùng. Phiên cũ không lấy nhầm bản bàn giao
  khi daemon chưa biết mã phiên. Phiên mới nhận đúng mục tiêu một lần.
- RSS tiến trình thử có khay hệ thống lần lượt là 53,68 MiB, 59,61 MiB và
  59,71 MiB. Đây là số đo tức thời. Chưa đo đỉnh bộ nhớ hoặc tải dài hạn.
  Chưa xác minh giao diện của Antigravity trên phiên thật, khả năng dừng
  retry nội bộ hay mức giảm quota ròng.

Phát lại tuần tự các trường thống kê đã bỏ nội dung riêng tư và đo 52.036 lần
gọi `CacheGuard.on_invocation` với SQLite tạm, trong thư mục không có Git.
Phép đo bỏ qua các lần khởi tạo và kiểm tra lại cùng sự kiện. Có 22 yêu cầu
dừng ở bước model và 81 ở bước lỗi, mỗi yêu cầu kèm một lý do, 315 bản bàn giao.
Không lần nào thêm `systemMessage`. Thời gian xử lý trung vị 0,587 ms, p95
1,249 ms, p99 2,142 ms và lớn nhất 177,218 ms. Các số này không tính thời gian
chạy chương trình hook, HTTP, thông báo hệ điều hành hay truy vấn Git.

### Lệnh kiểm tra từ thư mục gốc

Các kiểm thử native cần binary tương ứng với nền tảng trong `bin`. Chạy pytest
với `HOME` và `USERPROFILE` trỏ tới hồ sơ thử riêng để tránh tác động cấu hình thật.

```powershell
python -m py_compile chimera_tp/omega_spine/hook_router.py chimera_tp/omega_spine/agy_quota_slayer.py chimera_tp/omega_spine/cache_watchdog.py chimera_tp/omega_spine/cache_guard.py scripts/cache_watchdog.py tests/test_cache_watchdog.py chimera_tp/omega_spine/mnemosyne_cortex.py scripts/install_omega_spine_clients.py tests/test_cache_guard_policy.py scripts/prepare_rc_commits.py tests/test_prepare_rc_commits.py
ruff check chimera_tp/omega_spine/cache_watchdog.py chimera_tp/omega_spine/cache_guard.py scripts/cache_watchdog.py tests/test_cache_watchdog.py tests/test_cache_guard_policy.py
mypy --follow-imports=skip --ignore-missing-imports --explicit-package-bases chimera_tp/omega_spine/cache_watchdog.py chimera_tp/omega_spine/cache_guard.py scripts/cache_watchdog.py
python scripts/cache_watchdog.py replay --compare
python scripts/prepare_rc_commits.py --dry-run
python -m pytest -q --tb=short --disable-warnings tests/test_prepare_rc_commits.py tests/test_cache_guard_policy.py tests/test_cache_watchdog.py tests/test_agy_quota_slayer.py tests/test_omega_spine_mcp_hooks.py tests/test_exocortex_hooks_wire.py tests/test_exocortex_mnemosyne_guard.py tests/test_chimera_phoenix_reincarnation.py tests/test_omega_spine_native_hook.py tests/test_wave3b_hook_hygiene_and_output_diet.py tests/test_quota_cliff_defense.py tests/test_mnemosyne_unified.py tests/test_mnemosyne_v2_and_codex_sleeptrap.py tests/test_hook_zero_scan_accel.py tests/test_win_agent_turbo.py::test_s1_installer_wires_codex_hooks_json
```
