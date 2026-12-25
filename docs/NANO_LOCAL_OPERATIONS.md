# Nano trên máy Windows

Dùng `nano_zoom` để tìm đúng mã. Khi cần sửa, chuyển chính `sha256` và tên đã chọn sang giao dịch có kiểm thử. Với log và diff, lưu bản gốc để có thể đọc lại chi tiết. Lượt đọc có số liệu trong [Cockpit](http://127.0.0.1:12504/local) khi relay nhận diện được kết quả hoàn chỉnh trong lịch sử yêu cầu.

## Kiểm tra dịch vụ

Chạy trong PowerShell từ thư mục Chimera. Các lệnh đọc trạng thái và thống kê ở đây không đổi cấu hình dịch vụ.

```powershell
$relay = 'E:\DEV\Chung\.ch-relay\local-relay'
$reader = (Resolve-Path 'chimera_tp\omega_spine\nano_review.py').Path
$b = Invoke-RestMethod 'http://127.0.0.1:9780/.well-known/chimera.json'
$h = Invoke-RestMethod 'http://127.0.0.1:12500/healthz?lite=1'
$b | Format-List version, pid, runtime_source_dir, zero_weight
$h | Format-List pid, nanoReadsEnabled, runtimeSourceSync, runtimeAssetSync
```

Đối chiếu `bootHash` với `diskHash`, `loadedCount` với `diskCount` và sức khỏe hai nhật ký `usageJournal`, `quotaJournal`. Nếu cần đổi bản, chỉ chuyển qua quy trình phát hành được phép khi không có việc đang chạy. Daemon dùng bản phát hành riêng. Việc sửa tệp trong kho không tự cập nhật dịch vụ đó.

Bộ đọc JS dựa vào đường dẫn tuyệt đối do `CHIMERA_NANO_JS_ADAPTER` hoặc `~/.chimera/nano-js.json` cung cấp. Trên máy này, điểm vào nằm tại `local-relay/scripts/nano-ast.mjs`. Cần các mô-đun `nano/project.mjs`, `nano/patch.mjs` và `nano/review.mjs` cùng bộ. Nạp đủ bộ chuyển đổi trước khi thử tính năng mới trên JS. Kiểm tra lại khi thay một trong hai bản phát hành.

## Đọc và sửa theo cấu trúc

Trong `chimera_xray_batch`, truyền đường dẫn tuyệt đối của kho vào `repo` và đường dẫn tương đối vào `path`. Ví dụ sau chỉ đọc mã.

```json
{
  "repo": "E:/DEV/Chung/.ch-relay",
  "ops": [
    {
      "op": "nano_zoom",
      "path": "local-relay/src/server.js",
      "query": "processResponsesRequest",
      "where": "readUpstreamText"
    }
  ]
}
```

Nếu `kind` là `focus_outline`, lấy mốc đầu của khối cần đọc. Gọi lại với `focus` là tên chính xác, `section` là số dòng của mốc và `sha256` là giá trị vừa nhận. Dùng `next_offset` nếu cần thêm trang. Đọc chọn một đoạn có thể trả tối đa 60 dòng. Bộ sửa chỉ chấp nhận cả câu lệnh theo cây cú pháp, nên đoạn bị cắt sẽ bị từ chối.

Để xem trước, đưa `edits` vào `chimera_atomic_patch` với `dry_run: true`. Để ghi và thử một lần, dùng `chimera_hive_cortex` với `action: "turn_transaction"`. Ví dụ dưới đây là mẫu cho tệp thử `sample.py` chứa hàm `calc`. Thay thư mục, mã băm và lệnh kiểm thử bằng dữ liệu của dự án. Kiểm tra nội dung mới và đường dẫn trước khi ghi.

```json
{
  "repo": "C:/work/demo",
  "action": "turn_transaction",
  "edits": [
    {
      "path": "sample.py",
      "symbol": "calc",
      "sha256": "[sha256 từ nano_zoom]",
      "new": "def calc(x):\n    return x + 2"
    }
  ],
  "verify": {
    "cmd": "python -B -m pytest -q tests/test_sample.py",
    "use_cache": false,
    "force": true,
    "offload": "local"
  },
  "rollback_on_verify_fail": true
}
```

Với một khối con, thêm `section` vào edit và giữ đủ thụt dòng. Không ghép trường `old` hoặc lệnh xóa với dạng sửa này. Kiểm tra `ok`, `nano_edits`, `verify.exit_code`, `rolled_back` và `rollback_conflicts`. Khi gặp `anchor_stale`, đọc lại với mã băm mới. Khi gặp `nano_target`, kiểm tra tên, phạm vi câu lệnh và bộ chuyển đổi. Nếu có người khác ghi sau giao dịch, xem xung đột trước khi làm tiếp.

## Đọc log và diff

```powershell
node "$relay\scripts\tool-log.mjs" --nano-test $reader -- python -B -m pytest -q tests/test_nano_review.py
python -B -m chimera_tp.omega_spine.nano_review test $logFile --exit-code $testExit
python -I -B -S -X utf8 $reader diff $diffFile
```

Lệnh đầu tự tạo log mới và in đường dẫn đầy đủ. Hai lệnh sau nhận tệp sẵn có. Gán `$logFile`, `$testExit` và `$diffFile` từ lệnh gốc. Chỉ truyền mã thoát nếu biết rõ. Lệnh `test` đọc chứng cứ, không chạy lại chương trình. `tool-log.mjs` giữ mã thoát của lệnh con và trở về bản xem trước thông thường khi không có kết luận đáng tin cậy.

Với MCP, truyền các thao tác sau trong `ops` của `chimera_xray_batch` cho thư mục chứa tệp.

```json
[
  {"op": "nano_test_zoom", "path": "run.log", "exit_code": 1},
  {"op": "nano_diff_zoom", "path": "change.diff"}
]
```

- Đầu vào là tệp văn bản UTF-8 tối đa 4 MiB. Mỗi đối tượng kết quả có giới hạn 1.500 byte JSON. Toàn bộ khung giao thức còn có phần bao. Bản tóm tắt ưu tiên lỗi, giá trị kỳ vọng và thực tế, rồi tối đa 12 dòng vết gọi.
- Để đọc nguyên văn, giữ cùng `op` và `path`, thêm `raw_ref` của bản đầu và `offset: 0`. Tiếp tục bằng `next_offset` theo **byte UTF-8** đến khi giá trị là `null`. Nếu tệp đã đổi thì lấy lại bản tóm tắt. Không tự suy offset từ độ dài chuỗi.
- `moves` là ứng viên có khai báo cùng cấu trúc. `exact_runs` là chuỗi dòng giống nhau sau chuẩn hóa xuống dòng. Cả hai đều cần duyệt phần thay đổi còn lại, nhất là khi `unparsed_blocks`, `ambiguous` hoặc `omitted_*` lớn hơn 0.
- Qua MCP trực tiếp, `chimera_commit_verify` có tùy chọn `nano_test_zoom: true`. Phiên bản này chưa liệt kê cờ đó trong lược đồ cấp cao của trình khách. Nếu trình khách lọc tham số, dùng `--nano-test` hoặc đọc tệp bằng `chimera_xray_batch`. Tóm tắt trong bộ nhớ có `recall: false`. Luôn dựa vào mã thoát và kết quả xác minh, nhất là khi `status` bằng `conflict`.

## Đọc đúng số liệu

```powershell
node "$relay\scripts\nano\coverage.mjs" "$relay\data\local-usage.sqlite"
node "$relay\scripts\nano\rank.mjs" --observed-only 7
node "$relay\scripts\nano\seams.mjs" "$relay\src\server.js" --focus=processResponsesRequest
node "$relay\scripts\nano\seams.mjs" "$relay\src\admin-ui.js" --embedded
python -B -m scripts.nano_prefix_audit
```

`coverage.mjs` đo 5 giờ và 7 ngày, có thể thêm thời điểm chốt theo mili giây Unix làm đối số cuối. Cả hai khoảng dùng chung mốc cuối. Bảng **Phân tích → Đọc mã với Nano** dùng cửa sổ 7 ngày. Dữ liệu tổng hợp qua `/api/nano-usage` chỉ dành cho giao diện quản trị cục bộ.

Một lệnh có thể xuất hiện trong nhiều dòng lịch sử. Số lệnh được khử trùng theo mã gọi. Tỷ lệ Nano tính trên lệnh đã phân loại đọc nội dung. Lượt chỉ xem bản đồ không đóng góp vào tỷ lệ. Chênh lệch nội dung dùng mỗi cặp tệp và kích thước có đọc đích một lần, trừ các byte đã nhận, rồi chia 4. Hai bản sửa cùng kích thước có thể gộp chung. Nguồn có lượt đọc thô, số đo mâu thuẫn hoặc thiếu dữ liệu sẽ bị loại khỏi phép so sánh. Cửa sổ rộng hơn có thể cho số nhỏ hơn.

Kiểm tra `sessions.verifiedReadRows`, `sessions.readRows` và `sessions.groups`. Hệ thống chỉ cộng đầu vào và đầu ra đầy đủ từ nguồn `upstream`. Cache chưa biết được giữ là `null`. Tổng của một phiên còn bao gồm công việc khác. Để ước lượng tác động đến chi phí cần các nhóm công việc tương đương, bằng chứng đủ về cache và cách tính phí của nhà cung cấp.

`rank.mjs` chỉ đếm lượt quan sát được. `seams.mjs` phân tích ứng viên tách hàm, biến ngoài, ghi biến và các ràng buộc luồng điều khiển. Công cụ không tự sửa mã. Đánh giá thủ công các cảnh báo khi phân tích script nhúng.

`nano_prefix_audit` đo kích thước danh mục mặc định. Thêm `--o200k` khi đã có `tiktoken` và bộ nhớ đệm `o200k_base` cục bộ. Việc tính điểm hòa vốn cần độ dài tiền tố, phần đã có cache, kích thước sau chuyển, đơn giá tương đối và chi phí dựng lại. Kết quả thiếu đầu vào là `unknown`. Không có thao tác tự đóng phiên, thay mô hình hay tắt công cụ.

Xem [hướng dẫn đánh giá và phân vai](NANO_TOURNAMENT.md) để chạy bộ thử cục bộ. Chỉ dùng dữ liệu tổng hợp khi báo cáo. Giữ log, ảnh Cockpit, dữ liệu nhật ký và sao lưu ở thư mục riêng ngoài Git.
