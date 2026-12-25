# Đánh giá phương án rút gọn hàm và lớp bằng ShadowTournament

Chức năng chạy cục bộ trên mã và bộ thử do người vận hành tin cậy. Mọi kết quả là đề xuất. Lệnh không gọi nhà cung cấp mô hình, ghi đè mã nguồn, đăng ký bản vá để tự áp dụng hoặc khởi động lại daemon.

Xem [vận hành Nano trên Windows](NANO_LOCAL_OPERATIONS.md) để đọc log và diff, sửa theo tên hàm, kiểm tra bản sửa và đọc số liệu phiên. [Kết quả kiểm chứng ngày 25/12/2026](reports/261225_NANO_LOCAL.md) ghi rõ phạm vi các phép đo, bản đang chạy tại thời điểm thử và cách quay lui.

## Vận hành Nano v5.1 trên máy Windows

Dùng các lệnh sau từ gốc Chimera để xác nhận trạng thái hiện tại. Các lệnh kiểm chứng tạo báo cáo mới, không khởi động lại dịch vụ. Để lưu số liệu riêng trên máy, đặt tệp kết quả bên ngoài kho Git.

```powershell
$relay = 'E:\DEV\Chung\.ch-relay\local-relay'
$id = [guid]::NewGuid()
$out = Join-Path $env:LOCALAPPDATA "Tquota\nano-check-$id"
New-Item -ItemType Directory -Path $out | Out-Null
$beacon = Invoke-RestMethod 'http://127.0.0.1:9780/.well-known/chimera.json'
$health = Invoke-RestMethod 'http://127.0.0.1:12500/healthz?lite=1'
$beacon | Format-List version, pid, runtime_source_dir
$health | Format-List pid, startedAt, nanoReadsEnabled
node "$relay\scripts\nano\rank.mjs" --observed-only 3 "$out\reads-3d.json"
node "$relay\scripts\nano\rank.mjs" --observed-only 7 "$out\reads-7d.json"
node "$relay\scripts\nano\verify-clock.mjs" --production "$out\clock.json"
python -m scripts.verify_nano_projection "$relay\src\optimizer.js" chimera_tp/dashboard.py --port 9780 --output "$out\projection.json"
python -m scripts.verify_nano_roles $relay "$relay\test\fixtures\nano-prompt" --output "$out\roles.json"
```

### Đọc số liệu

`--observed-only` xếp theo phần mã thực sự được đọc trong các module `src/` của Tquota. Cửa sổ 1–90 ngày là giới hạn truy vấn, có thể dài hơn thời gian đã bật ghi. Đối chiếu `windowEnd` với thời điểm bắt đầu ghi và các lần gián đoạn. Lệnh chỉ trả số quan sát và ước lượng độ phủ, không dự báo theo tháng. Không kết hợp với `--from-git-churn`, hồ sơ CPU hay danh sách điểm vào.

- `matchedObservations` đếm các mục khớp trước khi gộp. Gửi lại lịch sử có thể làm số này tăng.
- `distinctCalls` đếm mỗi lời gọi một lần trên mọi tệp khớp, trước khi giới hạn danh sách. Mỗi tệp có `requests` riêng nên tổng các tệp có thể lớn hơn `distinctCalls`.
- `equivalentReads` cộng phần tệp đã đọc sau khi gộp các khoảng chồng nhau trong cùng lời gọi. `unmeasured` là số lượt thiếu phạm vi. `insufficient_data` có nghĩa là chưa đủ bằng chứng về độ phủ.
- `coveredSymbols` đối chiếu vùng dòng với mã nguồn tại thời điểm chạy báo cáo. Sau khi tệp đổi, xác nhận lại vị trí trước khi kết luận. Thống kê chưa đo tiền, token đã tính phí, chi phí cache hoặc chi phí viết lại.

Relay đọc `TQUOTA_NANO_READS` khi tiến trình khởi động. Giá trị đặt tường minh được ưu tiên, chỉ `1` bật đo. Khi biến vắng mặt, tiến trình `start` dùng tệp thường `nano-reads.enabled` trong thư mục dữ liệu của chính nó, chứa `1` ASCII, có thể kèm LF hoặc CRLF. Mặc định tắt. Để tắt, đặt biến thành `0` trong môi trường tiến trình hoặc đặt nội dung cờ thành `0` khi không có biến ghi đè, rồi khởi động lại an toàn. Xác nhận qua `nanoReadsEnabled` trên loopback. Không đưa tệp cờ hay nhật ký vào Git.

### Đọc mã qua MCP

Với tệp trên 800 dòng, vẫn dùng `chimera_surgical_bundle` trước theo hướng dẫn của kho. Sau đó có thể chuyển thẳng tới tên đã biết bằng một thao tác trong `chimera_xray_batch`.

```json
{
  "repo": "E:/DEV/Chung/.ch-relay",
  "ops": [
    {
      "op": "nano_zoom",
      "path": "local-relay/src/optimizer.js",
      "query": "extractLastPromptText"
    }
  ]
}
```

Khi tên khớp duy nhất và phần khai báo dài tối đa 150 dòng, `nano_zoom` trả nguồn kèm SHA-256. Mỗi trang mặc định tối đa 4.800 byte, nên một hàm ngắn theo dòng vẫn có thể cần nhiều trang. Nhiều kết quả sẽ trả `candidates` để chọn bằng `focus` là số dòng. Truy vấn không khớp trả tóm tắt với `matched=0`. Có thể dùng ngay `nano_projection` với `detail=summary` khi chưa biết tên. Mục lục lấy mẫu nên thêm `query` nếu cần tìm trên toàn chỉ mục.

Với hàm dài hơn 150 dòng, `nano_zoom` trả `focus_outline`. Thêm `where` lọc trên tên mốc cấu trúc. Ví dụ sau giúp định vị nhánh xử lý phản hồi mà không ghim số dòng vào hướng dẫn.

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

Chọn dòng bắt đầu từ kết quả. Ở thao tác tiếp theo, giữ `op`, `path`, `query`, bỏ `where`, đặt `section` bằng dòng đó và `sha256` bằng giá trị đã trả. Đoạn này có tối đa 60 dòng trong phạm vi hàm. Nếu `next_offset` khác null, tiếp tục với cùng tham số và `offset=next_offset` tính bằng byte UTF-8. Khi SHA thay đổi, lấy lại chỉ mục. Muốn đọc hết hàm từ đầu, dùng `nano_projection` với `focus` và SHA. Không dùng `complete` để kết luận trang cuối của một nội dung nhiều trang là toàn bộ nội dung.

Trên Desktop, trả trọn đối tượng JSON kết quả của `chimera_xray_batch` trong lời gọi `exec` có tên công cụ rõ ràng. Bộ đo chỉ xét cặp yêu cầu và kết quả hoàn tất có thể đối chiếu. Bản tóm tắt, tìm tên và bản đồ nhánh là điều hướng. Các trang mã có biên nhận được tính byte đã nhận, chỉ các dòng nguyên vẹn mới đóng góp vào độ phủ. Một lời gọi chứa nhiều thao tác có thể vừa điều hướng vừa lấy nguồn. Các trang `outline` có truy vấn được tính là điều hướng nếu biên byte và con trỏ khớp. Chỉ các trang mã có biên nhận dòng xác thực mới được tính là mã nguồn.

Trong một lần gửi lịch sử, bộ đo chỉ xét tối đa 96 lượt gần nhất, 96 phần cuối của mỗi lượt và tối đa 96 cặp đã hoàn tất gần nhất sau ranh giới yêu cầu của người dùng. Nhật ký mỗi lần giữ tối đa 32 sự kiện, ưu tiên lời gọi mới. Nếu cả lệnh gộp không vừa thì dừng trước lệnh đó. Khi chuyển qua 63 trang, bộ đo có thể ghi đủ qua 63 lần gửi liên tiếp, sau đó khử trùng theo mã lời gọi. Nếu chỉ nhận một lịch sử gộp cuối cùng thì không thể khôi phục toàn bộ các trang cũ. Nên đọc theo đích và gộp các thao tác ngắn vừa giới hạn trả kết quả.

### Bật có giới hạn và quay lui

Mặc định chỉ gợi ý. Cấu hình ở hồ sơ người dùng của daemon, bên ngoài kho. Ví dụ `%USERPROFILE%\.chimera\nano-intercept.json` trên máy Windows này.

```json
{
  "roots": ["E:/DEV/chimera-tp", "E:/DEV/Chung/.ch-relay"],
  "intercept": true,
  "prewarm": true
}
```

Hook chỉ xét lệnh đọc một tệp hỗ trợ lớn hơn 30 KiB, tối đa 2.500.000 byte, không giới hạn phạm vi, với phiên xác định và thư mục làm việc khớp đúng một gốc đã bật. Khi tóm tắt được tạo an toàn, lần đầu trả `deny` kèm tên và dòng. Lặp lại cùng lệnh trong 30 giây ở cùng phiên trên cùng tệp chưa thay đổi cho phép một lần đọc nguyên tệp. Đọc theo dòng không tiêu lượt này. Nếu thiếu chỉ mục hoặc thiếu định danh phiên, giữ nguyên các kiểm soát hiện hành. Cơ chế này phụ thuộc vào client gửi hook. Lệnh shell và yêu cầu MCP trực tiếp không tự chuyển hướng.

Bộ nhớ đệm giữ tối đa 48 chỉ mục nén, tổng tối đa 2 MiB. Sau khi `chimera_atomic_patch` ghi thành công, có thể làm nóng một tệp đã từng được lập chỉ mục, lớn hơn 30 KiB và không quá 1 MiB. Nếu đặt `auto_verify=true`, phải xác minh thành công mới làm nóng. Tác vụ nền chỉ chạy khi có số đo RSS dương dưới 58 MiB và không có lượt làm nóng khác. Thay đổi tệp bằng công cụ khác sẽ lập lại chỉ mục khi đọc.

Để quay lui từng tính năng, đặt `intercept` hoặc `prewarm` thành `false` trong tệp trên. Biến môi trường của daemon `CHIMERA_NANO_INTERCEPT` và `CHIMERA_NANO_PREWARM` có ưu tiên cao hơn cấu hình theo kho. Tránh đặt `1` trên toàn tiến trình nếu cần giới hạn gốc. `CHIMERA_NANO_HINTS=0` tắt cả gợi ý lẫn chuyển hướng.

### Cài bộ phân tích và đo lại

Từ gốc Chimera, sau khi đã đặt `$relay` và `$out` như phần đầu, dùng lệnh dưới cho bản cài mới. Trình phân tích TypeScript nằm riêng trong công cụ ngoại tuyến. Biến `CHIMERA_NANO_JS_ADAPTER` hoặc trường `adapter` trong `%USERPROFILE%\.chimera\nano-js.json` phải trỏ tới đường dẫn tuyệt đối của `scripts/nano-ast.mjs` trong relay. Bộ phân tích đọc `scripts/nano/project.mjs` đi kèm.

```powershell
npm.cmd ci --prefix "$relay\tools\nano-typescript" --ignore-scripts --no-audit --no-fund
python -m scripts.verify_nano_zoom "$relay\src\optimizer.js" extractLastPromptText --port 9780 --output "$out\zoom-small.json"
python -m scripts.verify_nano_zoom "$relay\src\server.js" processResponsesRequest --where readUpstreamText --port 9780 --output "$out\zoom-large.json"
node "$relay\scripts\nano\oracle.mjs" src/admin-usage-routes.js requestWindow 48 "$out\requests.json" 2 --conditionals
```

`verify_nano_zoom` đối chiếu từng byte với nguồn đã chuẩn hóa xuống dòng và kiểm tra biên nhận từng trang. Cả hai đường đo dùng cùng daemon. Chỉ số `reference_rpc_to_target` cộng mục lục, tìm tên và số trang cần đọc tuần tự đến hết đoạn đã chọn. `zoom_rpc_to_target` cộng bản đồ nếu có và các trang của đoạn. Đơn vị là byte phần thân phản hồi JSON-RPC. Thử nghiệm này không đo hạn mức. Cờ `--conditionals` của Oracle mở rộng đột biến sang hai nhánh của biểu thức ba ngôi, giữ nguyên bộ biến thể mặc định khi không truyền cờ.

### Phạm vi các bài kiểm chứng

Lớp CLOCK trong nguồn đã dùng phương án được duyệt. Dùng `verify-clock.mjs --production` cho trạng thái hiện tại. Các ví dụ bên dưới với biên nhận cũ và lớp ứng viên là quy trình tái lập trên đúng phiên bản nguồn trước khi áp dụng. Biên nhận lịch sử sẽ bị từ chối khi mã băm đã đổi.

`verify_nano_roles` chạy thử cục bộ với hàm `extractLastPromptText`. Chương trình kiểm tra hợp đồng, quyền từng vai trò, bộ thử độc lập và các đột biến. Nó không gọi mô hình hoặc sinh ứng viên. Phiên thật yêu cầu xác nhận đúng Astra và Neon khả dụng. Chỉ chuyển chữ ký, hành vi và ràng buộc đã duyệt. Không gửi mã, lịch sử, phương án khác hoặc bộ thử. Không dùng hai mức suy luận của Astra làm hai mô hình.

## Chạy lại trên máy Windows với nguồn phù hợp

Từ thư mục gốc Chimera, dùng Python 3.11 và Node 24 cùng Acorn trong dự án đích. Phiên kiểm chứng dùng Python 3.11.7, Node 24.19.0, Acorn 8.19.0 và tiktoken 0.14.0. Nếu bỏ `--model-tokens`, bảng xếp hạng dùng token cú pháp Acorn. Dự báo chỉ nhận kết quả `o200k_base`.

```powershell
$relay = 'E:\DEV\Chung\.ch-relay\local-relay'
$recipe = Join-Path $relay 'test\fixtures\nano-clock'
$key = Join-Path $HOME '.chimera\nano.key'
if (!(Test-Path -LiteralPath $key)) {
    python -c "from chimera_tp.omega_spine.nano_receipt import initialize_key; initialize_key()"
}
$report = Join-Path $env:TEMP ("nano-{0}.json" -f [guid]::NewGuid())
python -m chimera_tp.omega_spine.nano_tournament $relay $recipe --role scan
python -m chimera_tp.omega_spine.nano_tournament $relay $recipe --role author
python -c "import runpy,sys; sys.path.insert(0,'C:/Users/Admin/.cache/chimera-nano/tokens'); runpy.run_module('chimera_tp.omega_spine.nano_tournament',run_name='__main__')" $relay $recipe --model-tokens --seed 48121 --output $report
Get-Content -LiteralPath $report -Raw | ConvertFrom-Json | Select-Object status,winner,unit,baselineTokens,savedPerRead
```

Tệp kết quả phải là đường dẫn mới. Mã thoát 0 bao gồm cả quyết định `keep_original`. `test_suite_rejected` và `verification_failed` trả mã 1. Trên máy khác, cài tiktoken vào môi trường Python riêng và gọi trực tiếp `python -m chimera_tp.omega_spine.nano_tournament` với các tham số tương ứng. Lần nạp bộ từ vựng đầu tiên có thể cần kết nối mạng.

Khi trạng thái là `proposed`, kiểm tra toàn module trong bộ nhớ bằng đoạn sau. Hai lệnh đầu xem báo cáo đã lưu trên máy này.

```powershell
$report = 'E:\DEV\Chung\.ch-relay\docs\reports\261224_NANO_CLOCK_V2.json'
node "$relay\scripts\nano-proposal.mjs" $report
$prior = $env:TQUOTA_NANO_REPORT
try {
    $env:TQUOTA_NANO_REPORT = $report
    node --import "$relay\scripts\nano-proposal.mjs" --test --test-concurrency=1 "$relay\test\fastsh-algorithms-inheritance-20261210.test.js" "$relay\test\clock-cache-contract.test.js"
} finally {
    $env:TQUOTA_NANO_REPORT = $prior
}
```

## Kiểm thử độc lập và rà soát mã trong v3

Lệnh dưới đây chạy từ thư mục gốc Chimera trên Windows. Báo cáo mới được ghi vào thư mục tạm. Các công cụ này cần Node 24 và Acorn trong thư mục Tquota. Hai báo cáo v3 hỗ trợ đánh giá thủ công, tách riêng với biên nhận có chữ ký v2.

```powershell
$relay = 'E:\DEV\Chung\.ch-relay\local-relay'
$log = Join-Path $relay 'scripts\tool-log.mjs'
$id = [guid]::NewGuid()
$review = Join-Path $env:TEMP "nano-review-$id.json"
$oracle = Join-Path $env:TEMP "nano-oracle-$id.json"

node "$relay\scripts\nano\rank.mjs" 30 $review
node "$relay\scripts\nano\oracle.mjs" src/clock-cache.js SaturatingClockCache 48 $oracle
Get-Content -LiteralPath $oracle -Raw | ConvertFrom-Json |
    Select-Object status, killed, rate, stable, independent
node $log -- node --test --test-concurrency=1 "$relay\test\nano-audit.test.js" "$relay\test\nano-tournament.test.js" "$relay\test\clock-cache-contract.test.js" "$relay\test\fastsh-algorithms-inheritance-20261210.test.js"
node $log -- python -m pytest -q tests/test_nano_tournament.py tests/test_mcp_catalog.py tests/test_source_service.py tests/test_source_views.py tests/test_exocortex_hooks_wire.py tests/test_hook_zero_scan_accel.py tests/test_omega_spine_mcp_hooks.py
```

`inventory.mjs` phân tích cú pháp JS, MJS và CJS trong `src`, `scripts` và `test`. Nó theo dõi đường dẫn nhập tĩnh, tái xuất, một số lời gọi `require`, `import()` và URL có giá trị cố định. Các tệp không phân tích được và điểm nhập động được báo riêng. Tệp chạy độc lập, API công khai, nơi gọi ngoài kho và đường dẫn tạo lúc chạy có thể không xuất hiện trong đồ thị. Vì vậy, mỗi mục trong `findings` chỉ là một đề nghị kiểm tra. Công cụ không sửa hoặc xóa tệp.

`rank.mjs` đọc cửa sổ 1–90 ngày từ nhật ký SQLite và các bản lưu trữ đã kiểm tra. Mỗi lần đọc có mã định danh, nên việc gửi lại lịch sử hoặc đọc các khoảng chồng nhau trong một lần gọi không nhân đôi số liệu. Khi thiếu bằng chứng, kết quả là `insufficient_data`. Thứ hạng phản ánh token cú pháp Acorn ước lượng từ phạm vi mã đã đọc. Muốn dự báo phần giảm theo `o200k_base`, dùng lệnh `nano-proposal.mjs` với biên nhận v2. Phần vận hành v5 giải thích cách bật và kiểm tra số liệu tại máy.

`oracle.mjs` chọn bộ thử nhập trực tiếp tệp đích, loại bộ thử Nano và chạy các bộ được chọn trong tiến trình con với hồ sơ tạm. Chỉ dùng với mã và bộ thử tin cậy vì tiến trình vẫn có quyền của tài khoản hiện tại. Công cụ kiểm tra bản gốc trước và sau, đối chiếu tên ca, số lượng, mã băm nguồn, mã băm tệp kiểm thử và dấu nạp module. Các ca bị bỏ qua, thiếu bằng chứng nạp, quá hạn hoặc không khớp không được tính là phát hiện đột biến. Mỗi biến thể thay một vị trí trong bộ nhớ. Việc lấy mẫu trải từ đầu đến cuối khai báo, tối đa 48 biến thể. Mã thoát 0 yêu cầu ít nhất 10 biến thể khác nhau, phát hiện từ 85%, hai lượt đối chứng ổn định và không có kết quả chưa xác minh. `ready_for_review` vẫn cần người vận hành quyết định.

Khi một vai trò đang hoạt động, yêu cầu MCP ẩn danh hoặc không rõ phiên bị chặn. Máy chủ tự cấp mã phiên khi khởi tạo. Phiên mới trong thời gian cách ly giữ giới hạn sau khi vai trò kết thúc. Phiên thông thường được cấp trước đó vẫn dùng được trừ khi được gán vai trò. Giữ riêng mã phiên của bộ điều phối. Ràng buộc vai trò nằm trong bộ nhớ từng tiến trình. Để xử lý `edit_file` của Antigravity, hook nhận thêm `AbsolutePath`, `Edits`, `Target` và `Replacement`, chỉ đưa gợi ý khi dựng lại được nội dung của một tệp duy nhất.

## Kiểm tra v4 trên hai kho cục bộ

Từ gốc Chimera, chạy PowerShell với Node 24 và Python 3.11. Các lệnh dưới đây tạo tên tệp mới cho mỗi lần đo. Chỉ dùng mã và bài thử đã tin cậy. Hồ sơ tạm tách dữ liệu kiểm thử khỏi trạng thái mặc định của người dùng.

```powershell
$relay = 'E:\DEV\Chung\.ch-relay\local-relay'
$id = [guid]::NewGuid()
$out = Join-Path $env:TEMP "nano-v4-$id"
New-Item -ItemType Directory -Path $out | Out-Null
$env:CHIMERA_NANO_JS_ADAPTER = Join-Path $relay 'scripts\nano-ast.mjs'
python -m chimera_tp.omega_spine.nano_projection "$relay\src\server.js" --json
python -m chimera_tp.omega_spine.nano_projection chimera_tp/omega_spine/nano_tournament.py --focus mutation_gate
python -m chimera_tp.omega_spine.py_nano_oracle --days 30 --output "$out\scan.json"
python -m chimera_tp.omega_spine.py_nano_mutations chimera_tp.omega_spine.nano_tournament mutation_gate tests/test_nano_tournament.py::test_mutation_threshold tests/test_nano_tournament.py::test_mutation_threshold_boundaries --jobs 2 --limit 48 --output "$out\py.json"
node "$relay\scripts\nano\rank.mjs" --from-git-churn 30 "$out\priority.json"
node "$relay\scripts\nano\probe.mjs" "$out\loaded.json" test/clock-cache-contract.test.js test/fastsh-algorithms-inheritance-20261210.test.js test/nano-replay.test.js test/image-retry-regression.test.js
```

Thay `--focus` bằng `--line N` để tìm khai báo ngắn nhất chứa dòng N. Đầu vào MCP hỗ trợ Python, JS, MJS, CJS, TS, TSX, MTS và CTS dạng UTF-8, tối đa 2.500.000 byte. Trình phân tích đọc văn bản, không chạy mã đích. Khi thiếu trình phân tích JS, Python vẫn hiện được khai báo Python và có cảnh báo nếu gặp script nhúng. Chỉ mục ghi nhận các khai báo và một số tuyến HTTP có tiền tố nhận biết được. Tên ghép động hoặc mã tạo lúc chạy có thể thiếu. Khi cần chỉnh sửa, đọc lại nội dung tại `focus` và đối chiếu SHA-256.

Khi daemon đã nạp mã v4, gửi thao tác tường minh cho `chimera_xray_batch`. Các thao tác đọc cũ vẫn giữ giao diện cũ. Phiên vai trò bị giới hạn vẫn bị chặn.

```json
{
  "repo": "E:/DEV/chimera-tp",
  "ops": [
    {
      "op": "nano_projection",
      "path": "chimera_tp/omega_spine/nano_tournament.py",
      "focus": "mutation_gate",
      "limit": 4800
    }
  ]
}
```

Bỏ `focus` để xem danh mục. Nếu `next_offset` khác `null`, đặt `offset` bằng giá trị đó và chuyển tiếp trường `sha256` của phản hồi đầu. Giữ nguyên tệp và vùng chọn. Ghép các trường `content` theo thứ tự, không chèn dấu xuống dòng. Giới hạn trang là 256–6.000 byte UTF-8, có thể ngắn hơn vì chi phí mã hóa JSON. Trường `view_bytes` tính cho toàn nội dung trước đóng gói. Cache lưu chỉ mục, tối đa 16 bản và tổng 512 KiB dữ liệu đã tuần tự hóa. Giới hạn này chỉ áp dụng cho cache.

### Đánh giá ứng viên cục bộ

Dùng báo cáo có chữ ký mới của lệnh `nano_tournament` ở phần đầu. `forge.mjs` kiểm tra chữ ký và mã nguồn, sau đó đo khả năng phát hiện lỗi của các bộ thử nhập trực tiếp module gốc. Mục tiêu là 90% cho cả hai phạm vi, từng phạm vi có ít nhất 10 đột biến khác nhau. Đối chứng phải ổn định. Báo cáo liệt kê các vị trí chưa bị phát hiện. Vị trí tính tương đối theo phạm vi, nên so sánh mã băm biến thể trước khi cộng số lượng. `--compare` còn so kết quả từng đột biến của khai báo giữa một và nhiều tiến trình.

```powershell
$receipt = Join-Path $relay '..\docs\reports\261224_NANO_CLOCK_V4.json'
node "$relay\scripts\nano\forge.mjs" $receipt "$out\forge.json" 4 --compare
node "$relay\scripts\nano\verify-clock.mjs" $receipt "$out\comparison.json"
node "$relay\scripts\nano\oracle.mjs" src/clock-cache.js '*' 48 "$out\module.json" 4 --fail-fast
```

`verify-clock.mjs` so sánh một triệu thao tác trên năm mức giới hạn với hạt giống cố định 48121, kiểm tra kết quả trả về và dung lượng từng bước, so giá trị từng khóa và thống kê định kỳ. Phép kiểm này dành riêng cho ứng viên CLOCK. `oracle.mjs` dùng 1–4 tiến trình và ngưỡng cơ sở 85%. Khi dùng `--fail-fast`, công cụ ngừng giao việc mới nếu đã không thể đạt ngưỡng hoặc thiếu bằng chứng. Nó đợi kết quả TAP trọn vẹn của việc đã giao. Nếu bỏ dở, tỷ lệ để trống.

`rank.mjs --from-git-churn` chạy ngoại tuyến, bỏ qua nhật ký đọc và trả 20 mục. Sau tên tệp đầu ra có thể truyền hồ sơ hotspot hoặc `-`, tiếp theo là các tệp gốc thay cho `src/server.js`. Chỉ cộng thời gian cho đường dẫn và SHA-256 khớp. `probe.mjs` dùng V8 trong các tiến trình thử, chỉ lưu số đếm tổng hợp của module nguồn đã quan sát vào báo cáo. Chỉ số `loaded` và `called` đếm module đã nạp và module có hàm được gọi trong đúng tập thử đó. Không dùng chúng để suy ra số lượt đọc, mức tiết kiệm tháng hay quyết định xóa tệp.

Kết quả Python và phép đo số token được ghi ở [báo cáo kiểm chứng v4](reports/261224_NANO_VALIDATION_V4.md).

## Phạm vi và bằng chứng

- Đổi thư mục bài thử thành `test\fixtures\nano` để chạy lại hàm phân bổ ngân sách. `nano-clock` dùng lớp có nhiều phương thức cùng trạng thái và giữ nguyên phần còn lại của tệp. Bộ nạp kiểm tra một khai báo xuất, tên, danh sách phương thức công khai, hàm truy cập thuộc tính và số tham số. Các hằng số bên ngoài cần được khai báo trong đặc tả.
- Chế độ mặc định `--mode nano` chấp nhận kết quả trong biên nhiễu và yêu cầu giảm token. Nếu tăng từ 50 µs trở lên cho mỗi mẫu đo thì loại. Chỉ dùng `--cold-path` khi đã xác nhận đường ít dùng và chấp nhận chậm dưới ngưỡng đó. `--mode performance` yêu cầu Q3 của chênh lệch thấp hơn âm biên A/A và tốc độ tăng. Cả hai chế độ đều chặn khi bài tải lớn sai kết quả, tăng từ 50 µs trở lên hoặc chậm hơn 2 lần. Các ngưỡng tải lớn là lựa chọn của lần triển khai này.
- Bài thử dùng mỗi ca thứ 5 để đối chiếu riêng. Đột biến chỉ được thử trên phần công khai, ca biên và kiểm tra tác dụng phụ. Yêu cầu ít nhất 10 đột biến, phát hiện từ 85% và không có lần quá hạn. Mỗi phép đo gồm 7 vòng làm nóng và 33 vòng luân phiên hai bản gốc và một ứng viên. Thời gian tính theo mẫu, là một lần gọi hàm hoặc một chuỗi thao tác cache.
- CLI dùng Iron Cage và quyền đọc tệp của Node. Các gói `--role miner`, `tester`, `author`, `auditor --candidate clock.js` tách trường dữ liệu. Bộ điều phối dùng `with role_session(arena, root, recipe, "author") as (cid, packet)` trong suốt phiên. Truyền gói trong bộ nhớ và gắn đúng cid cho mọi lời gọi chuyển sang luồng khác trong cùng tiến trình. Hook và MCP chặn truy cập công cụ ngoài phạm vi. Các vai trò chạy ở tiến trình khác không tự kế thừa bảng phiên này. Thử nghiệm dùng ứng viên cục bộ và không gọi Astra hoặc Neon.
- Chỉ chạy bộ thử và adapter đã tin cậy. Chữ ký HMAC-SHA256 v2 bao phủ báo cáo trừ trường chữ ký. Chimera và Trinity đọc cùng tệp khóa 32 byte mặc định trong thư mục người dùng, có thể chọn đường dẫn tuyệt đối khác bằng `CHIMERA_NANO_KEY_FILE`. Không đặt khóa dưới dự án. Các tiến trình cùng tài khoản và có quyền đọc khóa thuộc cùng miền tin cậy. Không chia sẻ khóa theo Git. Trên máy khác tạo khóa riêng rồi đo lại. Các báo cáo v1 chỉ có giá trị lịch sử.
- Với Trinity, tạo run bằng `nano: true`. Khi ghi mã giai đoạn, truyền `nanoReport`, `sourceSha256`, `candidateSha256` đã đo độc lập và `verifyExitCode` thực của bộ thử tích hợp. Chữ ký xác thực báo cáo Chimera. Mã thoát của kiểm thử tích hợp do bên gọi cung cấp riêng.
- `CHIMERA_NANO_GATE` có ba giá trị `advisory` mặc định, `off` và `strict`. Kết hợp `strict` với `contract_gate="strict"` của atomic patch để chặn trước khi ghi. Python dùng AST chuẩn. JS, MJS, CJS và TS có kiểu có thể bỏ được dùng Acorn và bộ loại chú thích kiểu của Node 24. Chỉ định đường dẫn tuyệt đối của `scripts/nano-ast.mjs` bằng `CHIMERA_NANO_JS_ADAPTER` hoặc trường `adapter` của `~/.chimera/nano-js.json`. Không hỗ trợ JSX, TSX hoặc cú pháp TypeScript cần biến đổi mã. Khi chế độ nghiêm ngặt thiếu parser, lỗi phân tích sẽ chặn bản vá JS/TS. Với bản cũ quá lớn hoặc không đọc được, các phát hiện chưa xác lập tính mới chỉ là cảnh báo.
- `TQUOTA_NANO_READS=1` bật ghi mã băm và phạm vi đọc ở relay. Mặc định tắt. Lệnh `nano-proposal.mjs <report> [rewriteCost]` gộp khoảng dòng trùng trong cùng lời gọi, tính phần giao với mã được thay và đọc nhật ký 30 ngày. Khi chỉ có kích thước byte thì chỉ có thể ước lượng tỷ lệ toàn tệp. Thiếu mẫu thì dự báo và hoàn vốn để trống. Số token văn bản là giá trị trước nén và cache, độc lập với hóa đơn.

## Biên nhận kiểm chứng ngày 24 tháng 12

Trong `261224_NANO_BUDGETS_V2.json`, ba ứng viên đều qua 531 ca chức năng, bộ thử phát hiện 33/33 đột biến. Cả ba chậm hơn trên đầu vào thường nên hệ thống giữ nguyên hàm. Phiên bản quét lặp cũ đã được thay trong fixture bằng một lượt sau sắp xếp. Biến thể mới vẫn không qua tải lớn. Báo cáo v1 phản ánh mã thử cũ, không dùng để duyệt thay đổi mới.

Trong `261224_NANO_CLOCK_V2.json`, lớp cache giảm từ 1.362 xuống 959 token. Toàn tệp giảm từ 1.818 xuống 1.415 token khi nạp phương án vào bộ nhớ. 120 mẫu công khai, 30 mẫu giữ riêng và 11 ca biên đều khớp mô hình tham chiếu. Bộ thử bắt 48/48 đột biến. Trung vị 5.686,67 và 5.481,33 ns mỗi chuỗi nằm trong biên nhiễu. Bài tải 1.000 thao tác đo 74.600 và 74.266,67 ns. Hai tệp nguồn thật vẫn nguyên vẹn. Không suy ra mức tiết kiệm hàng tháng từ phép đo riêng lẻ.

Trong `261224_NANO_CLOCK_ORACLE_V3.json`, các bộ thử nhập trực tiếp lớp gốc phát hiện 43/48 biến thể trải trên cả lớp. Hai lượt đối chứng đều qua 14/14 ca. Kết quả 48/48 của v2 dùng một bộ thử và tập đột biến khác. Báo cáo `261224_NANO_REVIEW_V3.json` ghi nhận 6 mục cần duyệt trên 380 module nguồn, chưa có quan sát phù hợp trong 30 ngày. Xem `docs/reports/261224_NANO_VALIDATION_V3.md` trong kho Tquota để đối chiếu kết quả hai bản chạy riêng.
