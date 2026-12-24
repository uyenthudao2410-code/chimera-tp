# Đánh giá phương án rút gọn hàm và lớp bằng ShadowTournament v2

Chức năng chạy cục bộ trên mã và bộ thử do người vận hành tin cậy. Mọi kết quả là đề xuất. Lệnh không gọi nhà cung cấp mô hình, ghi đè mã nguồn, đăng ký bản vá để tự áp dụng hoặc khởi động lại daemon.

## Chạy lại trên máy Windows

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
    node --import "$relay\scripts\nano-proposal.mjs" --test --test-concurrency=1 "$relay\test\fastsh-algorithms-inheritance-20261210.test.js" "$relay\test\nano-tournament.test.js"
} finally {
    $env:TQUOTA_NANO_REPORT = $prior
}
```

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
