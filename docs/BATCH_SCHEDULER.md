# Bộ điều phối nhiều dự án của CHIMERA-TP

Bản 18.0.0 trên Windows có thêm chế độ thử nghiệm cho một tiến trình daemon. Mọi phiên gửi việc đến cùng tiến trình này dùng chung hàng đợi. Kết quả đo và những giới hạn đã biết nằm trong [báo cáo ngày 21 tháng 12](reports/dispatch_20261221.md).

## Chọn chế độ

Đặt `CHIMERA_BATCH_MODE` trong môi trường của tiến trình cần đo trước khi khởi tạo dịch vụ. Không có giá trị, giá trị lạ hoặc `legacy` đều chạy theo từng đợt như cũ, kèm bản sửa lỗi một worker. Chọn `shadow` để quan sát mức vượt ngân sách trong lịch cũ. Chọn `lab` cho hàng đợi chung, cơ chế dùng lại kết quả từng việc, chia sẻ phân tích cấu trúc theo nội dung và điều kiện nhận việc nền.

Chế độ được chọn ở máy chạy dịch vụ. Một yêu cầu MCP không được tự đổi chính sách của các phiên khác. Khởi tạo lại tiến trình thử với `legacy` để quay về lịch cũ. Chuyển biến trong một cửa sổ PowerShell mới không ảnh hưởng daemon đang chạy ở cửa sổ khác. Bản thử không tạo tác vụ định kỳ, đổi CPU affinity, ép xung, đặt mức ưu tiên toàn máy hay can thiệp phiên trình duyệt cá nhân.

### Kiểm tra cục bộ mà không thay dịch vụ đang chạy

Trong thư mục gốc của dự án, chạy với Python 3.11 trở lên. Bài thử daemon dùng thêm `psutil`. Cờ `--browser` cần Playwright và trình duyệt Chromium có sẵn.

```powershell
python -B -m benchmarks.batch_daemon --rounds 20 --browser
python -B -m pytest -q -p no:cacheprovider tests/test_batch_dispatch.py tests/test_batch_reuse.py tests/test_batch_integration.py
```

Bài thử tự bật `lab` trong tiến trình con. Nó dùng cổng loopback được hệ điều hành cấp, thư mục tạm, năm thư mục dự án thử và tắt daemon khi kết thúc. Ở vòng v3, `seconds` đo thời gian xử lý các lô, còn `observed_seconds` và `sampled_peak_mib` bao gồm cả bước kiểm tra trình duyệt nếu có. Trên Windows, `process_peak_mib` là đỉnh bộ nhớ thường trú do hệ điều hành ghi nhận từ khi khởi động tiến trình đến lúc đọc số liệu. Cả hai chỉ tính tiến trình Python chứa daemon và mã thử. Trình duyệt và tiến trình con có bộ nhớ riêng.

### Ví dụ chạy trực tiếp bằng Python

Đoạn dưới chạy hai bước trong thư mục hiện tại, không cần cài dịch vụ. Lệnh thứ hai in số byte của tệp bạn khai báo. Lần thứ hai đọc lại cùng đầu vào sẽ có `reuse=hit` nếu môi trường và công cụ không đổi.

```python
from pathlib import Path
import sys

from chimera_tp.platform.agent_symbiont import DirectExecEngine
from chimera_tp.platform.exec_batch import ExecBatchEngine

root = Path.cwd()
engine = ExecBatchEngine(DirectExecEngine(), mode="lab")
jobs = [
    {"id": "state", "argv": ["git", "--no-optional-locks", "status", "--short"]},
    {
        "id": "read",
        "argv": [
            sys.executable, "-I", "-B", "-S", "-c",
            "from pathlib import Path; print(len(Path('pyproject.toml').read_bytes()))",
        ],
        "cacheable": True,
        "complete_inputs": ["pyproject.toml"],
        "toolchain_id": sys.version,
        "use_warm_pool": False,
    },
]
for _ in range(2):
    result = engine.run_batch(jobs, cwd=root, confine_root=root)
    assert result["ok"], result["summary"]
    print([(j["id"], j.get("reuse", "dynamic")) for j in result["results"]])
print(engine.stats()["scheduler"])
```

Với daemon đã được cấu hình thí điểm, gửi cùng danh sách `jobs` trong `chimera_commit_verify` hoặc `ChimeraClient.agent_exec_batch`. SDK nhận `max_concurrency`, `use_cache` và `force`. Tên và schema công cụ MCP công khai không đổi. Các phần tử trong `jobs` là đối tượng. Bộ lập lịch có thể giới hạn dưới số worker mà từng lô đề nghị.

## Lập lịch và cách đọc kết quả

- Mỗi lô tối đa 16 việc và 4 worker. Hạn mức toàn tiến trình mặc định bằng số CPU logic, tối thiểu 1, tối đa 12. Việc nằm trong hàng đợi chưa chiếm một luồng chạy lệnh. Hàng đợi nhận nhiều nhất 512 việc đang chờ. Khi đầy, việc bị từ chối báo lỗi rõ ràng.
- `after` yêu cầu tất cả việc cha thành công. `after_any` chờ **tất cả** việc cha chỉ định kết thúc, kể cả lỗi hoặc bị bỏ qua. Nếu có cả hai trường, các điều kiện `after` vẫn phải đúng. Cha truyền `OUT_<id>` và `FILE_<id>` khi có log. Các giá trị `env` khai báo trực tiếp được áp dụng sau cùng.
- `fail_fast` trong `lab` dừng khởi chạy việc thường chưa bắt đầu khi đã thấy lỗi. Việc đang chạy được hoàn tất. Dùng `after_any` cho việc dọn dẹp. Nếu hai lệnh cùng ghi một tệp, cần khai báo thứ tự thực giữa chúng.
- Lịch xoay lượt theo thư mục gốc, bỏ qua lớp đang hết chỗ. Sau một chuỗi ba lượt nhẹ, việc tính toán đủ điều kiện được ưu tiên. Với cùng loại việc trong lô, ước lượng đường phụ thuộc còn lại giúp khởi chạy sớm bước có thể làm các bước sau phải đợi. Lịch sử thời gian dùng trung bình lũy thừa, tối đa 512 khóa trong RAM. Thời gian chạy học được chưa phải dự báo đỉnh RAM hay CPU cho mỗi lệnh.
- `results` vẫn theo thứ tự gửi. `waves` mô tả các tầng của đồ thị. Ở chế độ `lab`, hai việc khác tầng có thể chạy đồng thời khi không phụ thuộc nhau. `parallel_waves` mô tả tầng có thể chạy song song. Để đo thực tế hãy dùng `scheduler.peak`, `active`, `waiting` và `queue_ms`. `timeout_s` của lệnh tính từ lúc bắt đầu thực thi, chưa tính xếp hàng.
- Trên máy 12 CPU logic, số việc tính toán tối đa lần lượt là 7, 6, 5 khi tải bình thường, bận và cao. Tác vụ nặng được phép 2, 1, 1 lượt. Khi Commit đạt 96% hoặc RAM khả dụng còn tối đa 2,5 GiB, ngân sách giảm còn 5 việc, trong đó tối đa 2 việc tính toán. Việc đã chạy không bị cắt. Số luồng hoặc tiến trình con do công cụ bên dưới tự tạo có thể cao hơn hạn mức này.
- Đọc `engine.stats()` hoặc hành động `exec_batch_stats` của `chimera_hive_cortex` để xem mức tải, hạn mức, số việc chờ và thống kê cache. Chế độ quan sát báo `shadow_launches` và `shadow_would_queue` khi có dữ liệu.

## Khi nào có thể khai báo complete_inputs

Chỉ đánh dấu `cacheable: true` và điền `complete_inputs` nếu tác vụ thuần đọc, xác định, và **toàn bộ** tệp ảnh hưởng kết quả đã nằm trong danh sách. Ví dụ phù hợp gồm đếm dòng và phân tích cú pháp một tập tin cố định. Đừng dùng cho `git status`, lệnh ghi, kiểm thử dùng thời gian, mạng, dịch vụ, plugin tự nạp hoặc duyệt thư mục có thể phát sinh tệp mới. Khi phụ thuộc thư viện hay SDK ngoài danh sách, cần định danh đủ môi trường qua `toolchain_id` hoặc để lệnh luôn chạy.

Tối đa 256 tệp thường, tổng 16 MiB, đường dẫn tương đối với thư mục chạy việc. Liên kết, đường dẫn thoát gốc, tệp thiếu hoặc thay đổi khi đọc làm mất quyền sử dụng cache. Lệnh vẫn có thể chạy trực tiếp nếu đầu vào không đủ bằng chứng. Nếu dữ liệu đổi trong lúc một lệnh thành công, kết quả bị từ chối với `inputs_changed`. Ngoài tên lệnh và đối số, khóa tính đến đường dẫn, phiên bản công cụ, biến môi trường, stdin, dữ liệu kế thừa và nội dung thực. Cache trong RAM từng engine tối đa 64 mục trong 60 giây, chỉ nhận kết quả thành công gọn, không tách pipe và không cần đường dẫn log. Kết quả toàn lô vẫn có cơ chế xác thực riêng. Dùng `use_cache=False` để bỏ qua cache và `force=True` để chạy mới.

Chia sẻ xuyên thư mục chỉ áp dụng cho phân tích cấu trúc có cùng ngôn ngữ và cùng nội dung đã được đọc hợp lệ. Tệp và đường dẫn trả về thuộc yêu cầu hiện tại. Kết quả chạy lệnh, biến môi trường và cookie không được tái sử dụng xuyên thư mục.

## Truy vấn Git ngắn trên Windows

Chimera luôn chạy lại Git vì chỉ mục, tham chiếu và cấu hình có thể thay đổi dù các tệp nguồn vẫn giống nhau. Truyền danh sách `complete_inputs` cho Git sẽ bị từ chối. Để thử bỏ qua chương trình khởi động trung gian của Git for Windows, dùng ví dụ dưới với `engine` ở phần trên. Tùy chọn chỉ có tác dụng trong `lab`.

```python
import shutil

job = {
    "id": "repo",
    "argv": [
        shutil.which("git") or "git",
        "--no-optional-locks",
        "-c",
        "core.fsmonitor=false",
        "rev-parse",
        "--is-inside-work-tree",
    ],
    "native_git": True,
    "use_warm_pool": False,
}
row = engine.run_batch([job], use_cache=False)["results"][0]
print(row["preview"].strip(), row.get("native_git", False))
```

Trong kho Git trên máy đo, kết quả là `true True`. Giá trị đầu là phản hồi của Git. Giá trị sau cho biết Chimera đã chọn `mingw64\bin\git.exe` của cùng bản cài Git thay cho `cmd\git.exe`. Không thay đổi `PATH`. Chỉ áp dụng khi lệnh gốc là đường dẫn tuyệt đối trong `%ProgramFiles%\Git`, bố cục thư mục phù hợp và cờ trùng ví dụ. Các truy vấn được hỗ trợ gồm `rev-parse` với một trong bốn đối số `--is-inside-work-tree`, `--show-object-format`, `--show-toplevel`, `--git-dir`, hoặc `ls-files -- <đường dẫn>`. Không áp dụng cho lệnh có stdin hay môi trường bổ sung. Trường hợp khác giữ nguyên lệnh gốc, không tự thử lại lệnh đã chạy. Bỏ `native_git` để tắt tùy chọn này.

## Việc nền, trình duyệt và svhome

`ChronoPrecogEngine` và `prewarm_batch` dùng điều kiện tải máy trước khi chạy. Yêu cầu mới có thể khiến công việc dự đoán bị hoãn hoặc nhường trước khi thực thi. Không có cơ chế dừng cưỡng bức một tiến trình đã chạy. Bộ tóm tắt log `LocalGpuSlmClient` bỏ qua suy luận khi bận và dùng `smart_digest`. Các dịch vụ gọi thẳng một model khác vẫn hoạt động theo cấu hình của chúng.

Dùng `with client.browser_context(playwright, ttl_s=120) as context` để cấp context riêng trên Chromium do Chimera quản lý. Đóng theo khối `with` trả cả context và phiên. Chỉ dùng cho dự án tin cậy có thể cùng chia sẻ một tiến trình Chromium. Các context tách cookie và bộ nhớ web, song người có quyền CDP toàn trình duyệt vẫn có thể điều khiển các context khác.

Trong `lab`, lệnh MCP yêu cầu chạy từ xa trực tiếp phải đi qua `guarded_build`. Việc chọn `svhome` đã đo bằng `build_placement` còn phải khớp hồ sơ đầu vào, đường truyền SSH, tình trạng máy nhận và kiểm tra tại máy nhận. Từ chối vì `disk_reserve` giữ việc ở trạng thái hoãn. Khi SDK báo `batch_delivery_unknown`, hãy đối chiếu công việc gốc trước khi gửi lại để tránh tác dụng phụ lặp.

## Tái lập các phép đo

Chạy từ môi trường trung tính, không bật `CHIMERA_BATCH_MODE` trên tiến trình so sánh. Hai nhánh dùng cùng đầu vào và tự chọn chính sách trong cùng tiến trình đo. Mỗi lệnh tạo một báo cáo mới nếu thêm `--out` và tên tệp chưa tồn tại.

```powershell
$roots = @(
    'E:\DEV\chimera-tp',
    'E:\DEV\T-ONE',
    'E:\DEV\Chung\novel-hub',
    'E:\DEV\Chung\.ch-relay',
    'E:\DEV\HR STA\HD'
)
python -B -m benchmarks.batch_dispatch @roots --pairs 20
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --reuse --rotate
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --reuse
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --shape barrier
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --native-git
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --native-git --reuse --rotate
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --native-git --reuse
python -B -m benchmarks.batch_dispatch @roots --pairs 20 --native-git --shape barrier
$four = $roots[0..3]
python -B -m benchmarks.batch_dispatch @four --pairs 20 --native-git --reuse --rotate
python -B -m benchmarks.batch_dispatch @four --pairs 20 --native-git
$reports = (Get-ChildItem -Path 'docs/reports/dispatch_20261221_v3_*.json').FullName
python -B -m benchmarks.batch_audit @reports
```

Các phép đo đọc mã có trong Git, không nhập module hay chạy script của năm dự án. Việc luân phiên thay đổi danh sách tệp chỉ diễn ra trong bộ nhớ. Mã đo có kiểm tra trạng thái lệnh và so sánh đầu ra giữa hai phương án. `batch_audit` tính lại từ số liệu thô, kiểm tra giới hạn, số lượng lệnh và hàm băm đầu ra. Biến động tải nền và thay đổi của dự án có thể làm kết quả khác các số đã lưu.
