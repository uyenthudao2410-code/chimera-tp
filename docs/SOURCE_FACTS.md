# Dùng phân tích mã nguồn theo phiên bản trong CHIMERA-TP

**Dùng `refresh` nếu bạn cần biết mã đang có trên đĩa.** Dùng `pinned` khi cần hỏi nhiều lần về đúng phiên bản đã đọc. Một câu hỏi trên bản đã lưu có thể nhanh hơn rất nhiều vì Chimera đã có kết quả cho từng tệp. Mốc 100× chỉ có ý nghĩa khi nêu rõ số lượt và loại câu hỏi. [Báo cáo thử nghiệm trên 4–5 dự án](reports/source_20261221.md) ghi lại các trường hợp đạt và chưa đạt.

## Chạy ngay trên Windows

Trên máy đã đo, chạy [Start-SourceViews.ps1](reports/Start-SourceViews.ps1) trong PowerShell để mở sẵn 5 dự án. Thêm `-Once` để chạy một lượt rồi thoát và `-Json` nếu muốn xuất kết quả dạng JSON. Bạn có thể dùng trực tiếp lệnh Python bên dưới nếu máy không cho chạy tệp PowerShell.

```powershell
& 'E:\DEV\chimera-tp\docs\reports\Start-SourceViews.ps1'
```

Nếu dùng gói ZIP, giải nén trọn gói vào một thư mục mới, mở PowerShell tại đó rồi chạy `& '.\docs\reports\Start-SourceViews.ps1' -Once`. Trình mở dùng [run_source_views.py](reports/run_source_views.py) để kiểm tra SHA-256 của wheel v4 và nạp vào thư mục tạm. Sau khi thoát, Windows vẫn dùng môi trường Python cũ. Cần Python 3.11 trở lên trên Windows x64 và Git trong PATH khi chọn thư mục dự án. Nếu danh sách đường dẫn trên máy khác, dùng `-ProjectRoots @('D:\code\a','D:\code\b')` hoặc truyền trực tiếp đường dẫn cho Python như ví dụ sau.

```powershell
python -I -B .\docs\reports\run_source_views.py 'E:\DEV\chimera-tp' 'E:\DEV\T-ONE' --interactive
```

Ở thư mục gốc của mã nguồn đầy đủ, dùng Python 3.11 trở lên với môi trường của dự án. Ví dụ sau đã được thử trên máy `win-desktop`. Dấu nháy bảo toàn đường dẫn có khoảng trắng.

```powershell
Set-Location -LiteralPath 'E:\DEV\chimera-tp'
$projects = @(
    'E:\DEV\chimera-tp'
    'E:\DEV\T-ONE'
    'E:\DEV\Chung\novel-hub'
    'E:\DEV\Chung\.ch-relay'
    'E:\DEV\HR STA\HD'
)
python -B -m benchmarks.source_workbench @projects --literal 'def ' --literal 'class ' --interactive
```

Công cụ tạo một bản lưu trong tiến trình Python, chỉ đặt `CHIMERA_BATCH_MODE=lab` cho tiến trình đó. Không cần cài wheel, khởi động daemon hoặc chỉnh tệp cấu hình Codex. Thoát bằng `quit`. Khi bỏ `--interactive`, lệnh chạy một lượt `live`, `summary`, `first`, `refresh` rồi tự đóng. Thêm `--json` để lấy mỗi kết quả trên một dòng.

Khi truyền thư mục, lệnh tự chọn **một mẫu** tối đa 64 tệp và 1 MiB mỗi dự án, theo thứ tự Git. Tệp mới chưa theo dõi và dự án con trong thư mục bị loại khỏi mẫu có thể không được đưa vào. Một kết quả trên mẫu chỉ nói về mẫu đó. Xem `files N` trước khi chọn tệp theo số.

Ví dụ sau chạy ngay trong phiên tương tác.

```text
files 1
only 1 2 3
summary
first
update 1 2
refresh
quit
```

- `files 1` liệt kê tệp thuộc dự án thứ nhất, đánh số từ 1. `only 1 2 3` tính lại thống kê trên tệp số 2 và 3 trong bản lưu của dự án ấy.
- `summary` lấy tổng của tất cả dự án. `first` lấy tối đa ba tệp đầu mỗi dự án. Cả hai đọc bản lưu.
- `update 1 2` đọc lại tệp số 2 của dự án thứ nhất và giữ các mục còn lại như cũ. Chỉ dùng khi bạn biết chính xác tệp nào đã sửa. Lệnh này không sửa mã nguồn.
- `refresh` kiểm tra mọi tệp trong danh sách hiện tại. `live` khởi tạo lại từng bản từ danh sách đã chọn lúc mở phiên. Muốn thêm tệp vào danh sách của công cụ, mở lại phiên với danh sách mới.
- Khi gặp `snapshot_unavailable`, chạy `live` để tạo phiên bản mới. Khi thao tác thất bại, kiểm tra trạng thái từng dự án. Bản cũ của dự án bị lỗi vẫn là dữ liệu lịch sử.

Để chọn đúng các tệp quan tâm, tạo tệp JSON UTF-8 của riêng bạn rồi truyền `--manifest` thay cho danh sách thư mục. Đường dẫn dự án phải tuyệt đối. Tên tệp tính từ gốc dự án.

```json
[
  {
    "repo": "E:/DEV/chimera-tp",
    "paths": [
      "chimera_tp/platform/client.py",
      "chimera_tp/platform/syntax_worker.py",
      "chimera_tp/omega_spine/source_scan.py"
    ]
  }
]
```

```powershell
python -B -m benchmarks.source_workbench --manifest .\inputs.json --literal "def " --interactive
```

## Sử dụng từ Python

Đoạn dưới dùng bộ nhớ cục bộ, giữ nguyên cấu hình của tiến trình gọi bên ngoài. Chạy trong một tệp Python riêng bằng môi trường của dự án.

```python
import os
from pathlib import Path

from chimera_tp.platform.source_views import SourceViews

os.environ["CHIMERA_BATCH_MODE"] = "lab"
repo = Path("E:/DEV/chimera-tp").resolve(strict=True)
a = "chimera_tp/omega_spine/source_scan.py"
b = "chimera_tp/omega_spine/source_facts.py"

with SourceViews() as views:
    def ask(**options):
        row, = views.query([dict(repo=repo, **options)])
        if not row["ok"]:
            raise RuntimeError(row["error"])
        return row

    first = ask(paths=[a, b], literals=["def ", "class "], top=2)
    one = ask(action="pinned", snapshot_id=first["snapshot_id"], select=[a])
    branch = ask(action="derive", snapshot_id=first["snapshot_id"], update=[a])
    checked = ask(action="refresh", snapshot_id=branch["snapshot_id"])
    print(one["source"], one["disk_checked"], one["summary"]["files"])
    print(branch["source"], branch["disk_checked"], branch["derived"])
    print(checked["source"], checked["disk_checked"], checked["derived"])
```

Kết quả mong đợi khi hai tệp tồn tại và đọc ổn định như sau.

```text
snapshot 0 1
delta 1 True
disk 2 False
```

Một lần `views.query([...])` nhận từ một đến tám yêu cầu. Mỗi mục có `repo` riêng. Danh sách kết quả đi theo thứ tự đầu vào, từng mục có `ok`. Hai yêu cầu không tạo một giao dịch chung. Đọc đồng thời những thư mục khác nhau có thể quan sát các thời điểm khác nhau.

## Dùng qua MCP và SDK

Cần một tiến trình Chimera chạy đúng mã của bản thử nghiệm và được bật `lab` từ lúc khởi động. Biến môi trường của trình khách không thay đổi daemon. Gói này giữ nguyên cấu hình dịch vụ ở cổng 9780.

- `SourceViews("http://127.0.0.1:PORT")` dùng một kết nối nội bộ và gửi một mảng JSON-RPC qua `/mcp` cho mỗi lô. Thay `PORT` bằng cổng thật của máy chủ thử nghiệm. Cú pháp mảng dành cho máy chủ Chimera có hỗ trợ. Không giả định mọi máy chủ MCP đều hiểu mảng này.
- Có thể dùng `connect(app="source-review", anchor_url=url, auto_register=False).source_views()` từ `chimera_tp.platform.client`. Để yêu cầu đúng máy chủ, kiểm tra `client.available` trước khi mở phiên. SDK chọn bộ nhớ nội bộ nếu không phát hiện dịch vụ ngay từ đầu. Sau khi ràng buộc với máy chủ, lỗi vận chuyển được trả về cho ứng dụng. Thư viện không tự chạy lại yêu cầu ở nơi khác.
- Khi kiểm tra toàn bộ đầu vào trên nhiều dự án, phép đo dùng các kết nối độc lập để chạy song song. Trong một POST gộp, máy chủ xử lý các mục lần lượt. Gộp phù hợp với truy vấn bản lưu và cập nhật nhỏ.
- Với `chimera_xray_batch`, gửi `repo` tuyệt đối và `conversation_id` riêng, giữ nguyên cho các lần hỏi tiếp theo. Mỗi thao tác sử dụng `op="source_facts"`. Ví dụ dưới dùng tham chiếu giữa hai thao tác trong cùng lô.

```json
{
  "repo": "E:/DEV/chimera-tp",
  "conversation_id": "source-inspection-demo",
  "ops": [
    {
      "id": "base",
      "op": "source_facts",
      "action": "live",
      "paths": [
        "chimera_tp/omega_spine/source_scan.py",
        "chimera_tp/omega_spine/source_facts.py"
      ],
      "literals": ["def "]
    },
    {
      "op": "source_facts",
      "action": "pinned",
      "snapshot_id": "$base.snapshot_id",
      "select": ["chimera_tp/omega_spine/source_scan.py"]
    }
  ]
}
```

## Ý nghĩa kết quả và giới hạn

**Phiên bản và dữ liệu hiện tại.** `live` đọc một danh sách mới. `refresh` băm lại mọi tệp, có thể nhận `paths` thay thế. Chỉ tệp có nội dung mới mới cần phân tích. `derive` nhận `update` và/hoặc `remove`, tạo nhánh mới, kế thừa hạn của bản gốc. `remove` chỉ bỏ mục trong danh sách. `pinned` có thể nhận `select` để hạn chế tập tính tổng. Các thao tác này không tự tìm tệp vừa tạo. Nếu tệp bị đổi tên, hãy gửi cả danh sách mới cho `refresh` hoặc truyền rõ tên cũ và tên mới cho `derive`.

`source` nhận một trong ba giá trị `disk`, `snapshot`, `delta`. `derived=true` cho biết bản còn chứa phần kế thừa chưa đọc lại. `disk_checked` tính số tệp logic được kiểm tra, `analyzed` tính số tệp cần phân tích. Quá trình kiểm tra có thể đọc một tệp nhiều lần. Mã băm được đối chiếu giữa các lượt đọc và kiểm tra thuộc tính tệp, kể cả khi mốc thời gian và kích thước giữ nguyên. Nếu phát hiện xung đột, lần đọc bị từ chối. Cách này không cung cấp giao dịch nguyên tử của hệ thống tệp. Khi cần chốt bản phát hành vẫn phải dùng bước kiểm chứng của dự án trên mã đã chốt.

`snapshot_id` là mã ngẫu nhiên để tìm phiên bản trong bộ nhớ. `snapshot_revision` đại diện cho toàn bộ danh sách theo thứ tự, đường dẫn, nội dung và các chuỗi tìm kiếm. Khi chọn một nhóm nhỏ, trường này vẫn đại diện cho bản gốc. `summary.content_sha256` là SHA-256 trên chuỗi các digest nhị phân theo thứ tự tệp được chọn, không bao gồm tên. Các mã này không thay thế chứng nhận build hoặc định danh phiên bản công cụ.

**Thống kê.** `lf` đếm byte xuống dòng LF. `symbols` đếm lớp, hàm và hàm bất đồng bộ trong cây cú pháp Python. Mỗi tệp Python lỗi cú pháp đóng góp −1 theo định dạng phép đo cũ. Cộng lại `python_parse_errors` để lấy số khớp của các tệp phân tích được. Với JavaScript và TypeScript, bộ đếm chỉ tìm các mẫu từ khoá `class|function|const|export|import|interface` trước khoảng trắng, nên có thể tính cả chú thích hoặc chuỗi. `literal_counts` đếm chuỗi byte UTF-8 có phân biệt hoa thường và không chồng lấn. `top` trả nhiều nhất năm tệp theo tổng số lần khớp, số khai báo rồi tên.

**Giới hạn.** Mỗi bản tối đa 256 tệp, 256 KiB mỗi tệp, tổng 8 MiB. Đuôi hỗ trợ gồm `.py`, `.js`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.jsx`. Có thể tìm tới tám chuỗi, mỗi chuỗi dài 1–80 ký tự trên một dòng. Không theo liên kết tượng trưng hoặc junction. Kho phiên bản giữ tối đa 32 bản hoặc 1.536 mục tệp cho mỗi máy chủ, loại bản ít dùng gần đây nhất khi đầy. Hạn tối đa 180 giây kể từ lần đọc toàn bộ. Hỏi lại không kéo dài hạn. Phiên bản có thể bị loại sớm, kể cả khi chưa hết 180 giây.

**Bộ nhớ và quyền truy cập.** Kho phiên bản giữ thống kê, tên tệp, chuỗi tìm kiếm và digest. Nội dung tệp và cây cú pháp chỉ cần trong lúc phân tích. Các lớp truyền tải, ghi nhật ký hoặc xử lý phản hồi dài có quy tắc lưu riêng. Tránh truyền bí mật làm chuỗi tìm kiếm. Phạm vi hội thoại giúp tách dữ liệu, không thay thế xác thực. Trình khách gộp chỉ nhận địa chỉ HTTP `127.0.0.1` có cổng rõ ràng.

**Quay lại cách cũ.** Thoát công cụ hoặc đóng `SourceViews`. Trên đường MCP, cấu hình mặc định `legacy` và chế độ `shadow` đều trả `source_facts_requires_lab`. Tính năng không thay đổi bộ lập lịch mặc định hoặc tự điều hướng các truy vấn Codex đang hoạt động. Xem [tài liệu bộ điều phối](BATCH_SCHEDULER.md) về phạm vi các chính sách thực thi.
