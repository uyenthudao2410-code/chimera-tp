# CHIMERA-GENESIS v29

GENESIS bổ sung ba giai đoạn của kế hoạch vào anchor CHIMERA hiện có. Đầu vào của bộ định tuyến là năng lực đã đo, mức tin cậy do chủ máy cấp và hợp đồng của tác vụ. Đầu ra là tham chiếu CAS đã được máy gửi kiểm chứng. Mã giao thức là `chimera.genesis.v29`. Bản phân phối Python tiếp tục lấy phiên bản từ `chimera_tp.__version__`.

## Chạy thử tại máy này

Từ thư mục kho mã trên Windows, tạo một môi trường Python 3.11+ và khởi động một kernel Island với thư mục dữ liệu riêng. Cổng `0` cho phép hệ điều hành chọn cổng trống. Với `--ready-events`, ba dòng JSON lần lượt cho biết tensor vừa đo, địa chỉ HTTP và khóa công khai đã sẵn sàng. Dịch vụ giữ cổng đến khi nhấn Ctrl+C.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install ".[genesis]"
.\.venv\Scripts\chimera-genesis.exe --home "$env:TEMP\chimera-genesis-demo" --mode island --port 0 --ready-events
```

Trên anchor đầy đủ, `chimera-tp daemon` phục vụ Dashboard và cùng các route dưới đây. Beacon `/.well-known/chimera.json` quảng bá trường `genesis`. `GET /v1/genesis/status` khởi tạo dịch vụ theo nhu cầu. Anchor tự khôi phục membership ở lần khởi động sau khi thư mục Mycelium đã có `genesis/authority.sqlite3`. Kernel riêng dùng mặc định loopback, cổng 9782 và thư mục `~/.chimera-genesis`.

## 1. Năng lực, topology và quyền

| Nhu cầu | Cách xử lý |
|---|---|
| Phần cứng | Đo CPU bằng BLAKE2s trên 512 KiB, báo MiB/s, số luồng, RAM khả dụng, GPU/VRAM, nhiệt độ nếu cảm biến hỗ trợ, OS, kiến trúc và công cụ tìm thấy. Các trường tên lịch sử `*_gb` dùng GiB. |
| Thông tin tại chỗ | `POST /v1/genesis/labels` nhận nhãn `net`, `power`, `disk_tier` và danh sách `extra_tools`. Mạng office/residential/VPS và lịch cấp điện là dữ kiện chủ máy biết rõ nhất. Nhãn được lưu bền. Khi thiếu bằng chứng, giá trị là `unknown` hoặc `null`. |
| Phát hiện LAN | Anchor có địa chỉ nghe LAN ở chế độ Federated phát beacon Ed25519 bằng multicast IPv4 phạm vi một liên kết. Máy mới xuất hiện trong `candidates`. Chủ máy xác nhận khóa khi cấp quyền lần đầu. Peer đã ghi danh có thể đổi IP và được nhận lại qua chữ ký. Với VPN hoặc mạng chặn multicast, dùng URL đã ghi danh. |
| Topology | Một máy chạy Island, hai máy giao tiếp P2P. Từ ba máy đã ghi danh trở lên, các máy Personal tự tính hub chính và dự phòng theo nguồn điện, uptime rồi khóa công khai để phân xử hòa. Heartbeat gia hạn lease 2,4 s theo đồng hồ monotonic của máy nhận. Khi đường trực tiếp lỗi, Personal thử chuyển tiếp nguyên bản tin mã hóa qua hub. |
| Dashboard | Nhóm các nút thật theo GPU, lưu trữ, tính toán và mất liên lạc. Bấm một nút để xem năng lực và lọc nhật ký. Tab lưới hiển thị đếm ma sát, số mẫu A/B và quyết định canary. |

| Ring | Biên quyền của GENESIS |
|---|---|
| 0 · Island | Tính toán và CAS cục bộ, nhập spore đã ký từ file. Kernel mặc định chỉ nghe loopback. |
| 1 · Personal | Giao việc, CAS theo project, replay ẩn danh, chuyển tiếp qua hub và phân phối spore. |
| 2 · Team | Chỉ chạy cell và đọc/ghi CAS trong project được cấp. Grant Ed25519 có hạn dùng 120 s, máy nhận kiểm lại project, fuel và dung lượng bộ nhớ trên mỗi yêu cầu. Phạm vi `personal` được dành riêng cho chủ máy. |
| 3 · Spore Commons | Nút nhận gửi GET tới nguồn đã ghim khóa. Gói nhận gồm policy, cell công khai và dấu hiệu lỗi ABI đã ký. Trong chế độ này, GENESIS không phát beacon, heartbeat, trace hay mã băm nội bộ. GET vẫn có địa chỉ mạng nguồn như mọi kết nối IP. |

Để ghép hai máy, đặt Mycelium ở chế độ `federated` trên cả hai. Đọc `identity` qua loopback của từng máy rồi gọi `POST /v1/genesis/enroll` trên mỗi bên với `{"key":"<khóa bên kia>","url":"<origin bên kia>","ring":1}`. Với Team, dùng `ring: 2`, cùng tên `project` và các hạn mức `fuel`, `memory_mib`. `POST /v1/genesis/revoke` nhận trường `key`. Các API quản trị GENESIS yêu cầu kết nối và Host loopback. Peer dùng route bản tin mã hóa riêng. Lõi gọi libsodium qua extension đi cùng PyNaCl. Chữ ký dùng Ed25519, kênh mã hóa dùng khóa Curve25519 chuyển đổi từ danh tính đó. Mỗi yêu cầu sinh một challenge dùng một lần để nhận phản hồi. Máy nhận ghi bền nonce của thao tác có hiệu ứng trước khi thực hiện. [Chữ ký libsodium](https://doc.libsodium.org/public-key_cryptography/public-key_signatures) · [Mã hóa xác thực libsodium](https://doc.libsodium.org/public-key_cryptography/authenticated_encryption).

## 2. Intent, CAS và cell

Ví dụ sau chạy được với kernel ở trên hoặc anchor đầy đủ. Gán biến môi trường `CHIMERA_GENESIS_URL` bằng địa chỉ kernel nếu dùng cổng động. Cell trả lại vùng dữ liệu đầu vào. Máy gửi tự tính digest, gửi hợp đồng và đối chiếu kết quả.

```python
import base64
import hashlib
import json
import os
from urllib.request import Request, urlopen

from wasmtime import wat2wasm

base = os.environ.get("CHIMERA_GENESIS_URL", "http://127.0.0.1:9780")

def post(path, body):
    req = Request(base + path, data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=15) as response:
        return json.load(response)

data = b"Chimera Genesis"
expected = hashlib.blake2s(data).hexdigest()
wasm = wat2wasm('(module (memory (export "memory") 1) '
                '(func (export "run") (param i32) (result i32) local.get 0))')
cell = post("/v1/genesis/cells/sign", {
    "name": "echo", "wasm": base64.b64encode(wasm).decode()
})
source = post("/v1/genesis/cas/put", {"data": base64.b64encode(data).decode()})
result = post("/v1/intent/submit", {
    "privacy": "local_only",
    "needs": {"cpu_threads": 1},
    "disruption_budget": {"memory_mib": 4, "fuel": 100000, "wall_ms": 5000},
    "io_cas": {"cell": cell["digest"], "inputs": [source["digest"]]},
    "verifier": {"blake2s": [expected]}
})
assert result["shards"][0]["verified"] and result["shards"][0]["output"] == expected
```

- Năm trường cấp ngoài là `needs`, `privacy`, `disruption_budget`, `io_cas` và `verifier`. Trong `io_cas`, `cell` và từng phần tử của `inputs` là digest BLAKE2s. Project tùy chọn cũng nằm trong `io_cas`. API vẫn đọc được hai trường `cell` và `project` ở cấp ngoài của client cũ. Hai giá trị khác nhau cho cùng một trường bị từ chối.
- `needs` nhận dạng đối tượng hoặc các biểu thức như `["cpu>=8T", "vram>=12GB", "tools:autocad"]`. Các ràng buộc được kết hợp bằng AND. Bộ giải loại nút ngoài phạm vi quyền, dung lượng hoặc ngân sách trước khi xếp Pareto theo RTT, tải CPU, tốc độ CPU và RAM trống.
- `privacy` nhận `local_only`, `personal_mesh` hoặc `zk_sandbox`. Với Team, tác giả và token phải khớp project ở máy nhận. `disruption_budget` còn hỗ trợ tải CPU tối đa, RAM dự phòng, thời gian không có người dùng, nhiệt độ tối đa và chính sách pin.
- ABI 1 dùng WASM v1 với hai export `memory` và `run(i32) -> i32`. Sandbox chép input vào offset 0, gọi `run` với số byte và đọc số byte kết quả từ offset 0. Gói ký đầy đủ có kích thước dưới 50.000 byte. Mỗi lần chạy dùng một tiến trình Wasmtime riêng. Import host, WASI, filesystem và mạng đều nằm ngoài ABI. Việc phát hiện AutoCAD/Docker trong tensor chỉ phục vụ chọn máy. Cell ABI 1 không thể gọi các công cụ host đó.
- Mirage lưu từng object BLAKE2s, giới hạn 1 MiB/object, có ACL theo project. Hợp đồng mang digest. Khi bên nhận thiếu object, giao thức truyền blob mã hóa và kiểm lại hash. Lần sau dùng lại bản đã có.
- Kernel riêng nhận upload JSON từ 64 KiB qua file tạm và dùng một tiến trình ngắn hạn để kiểm JSON/base64. Đọc object đi thẳng từ Mirage qua bộ giải nén có giới hạn. HTTP mã hóa base64 theo khối khi trả về. Worker WASM nhận input và trả output dạng nhị phân qua các file tạm riêng của tác vụ. Khi một upload lớn đang chạy, upload lớn khác có thể nhận HTTP 429 và thử lại.
- Từ 1 đến 32 input độc lập tạo thành các shard có thứ tự. Tối đa năm nút chạy song song. Nút từ chối, timeout hoặc kết quả sai sẽ khiến điều phối viên thử nút tiếp theo. Một cell chỉ có hiệu ứng trả byte nên việc chạy lại an toàn. Máy gửi kiểm `verifier.blake2s` cho từng shard hoặc chạy `verifier.cell` cục bộ và yêu cầu kết quả đúng một byte `01`.
- Linux nhận tác vụ từ peer qua transient unit và reservation của `peer_guard`. Kernel trả trạng thái trì hoãn khi máy nhận thiếu các giới hạn đã cấu hình. [Wasmtime, mô hình bảo mật](https://docs.wasmtime.dev/security.html).

## 3. Ma sát, thử nghiệm và hoàn tác

Luồng sự kiện daemon, lượt đọc CAS và kết quả intent cấp dữ liệu cho năm bộ đếm. Các tín hiệu gồm cùng thao tác xuất hiện từ lần thứ ba, độ trễ trên 500 ms, RAM/CPU/nhiệt vượt ngưỡng quan sát, miss hoặc payload tăng bất thường, cùng chữ ký lỗi xuất hiện từ hai lần. Personal trao đổi số đếm và token lỗi theo challenge của máy đối chiếu. Dữ liệu gốc, đường dẫn và stacktrace đều ở lại bên phát. Nguồn đo bên ngoài có thể gửi quan sát qua `POST /v1/genesis/observe`.

Trong khoảng 22:00–06:00 theo giờ địa phương, scheduler ưu tiên nút Personal rảnh. Replay dựng object tổng hợp theo kích thước và thứ tự truy cập đã ẩn danh, đo đọc đĩa, giải nén và kiểm hash trên cùng workload. Ba ứng viên cache chứa 8, 32 hoặc 128 object, tổng dữ liệu tối đa 2 MiB. Mức thắng tính từ trung vị A/B với thứ tự chạy đảo chiều. Mức giảm ít nhất 15% mới tạo đề xuất. `POST /v1/genesis/replay` cho phép chủ máy chạy phép đo ngay.

- **Duyệt** mở cửa sổ canary 60 s. Trên lượt đọc thực, thử cả chính sách trước và sau, đối chiếu byte, đo hai đường đọc luân phiên. Cần ít nhất bốn cặp mẫu và mức giảm ít nhất 15% để giữ biến thể.
- **Hủy** đóng đề xuất. Kết quả sai, áp lực tài nguyên hoặc chậm đáng kể trong canary khiến hệ thống quay lại cấu hình trước. Hết thời gian mà thiếu bằng chứng cũng hoàn tác. Khởi động lại giữa canary khôi phục chính sách trước đó từ SQLite.
- Spore mang policy đã qua canary, cell thuộc scope `commons` do chủ máy chọn chia sẻ và dấu hiệu lỗi ABI bất biến của chính các cell công khai đó. Lỗi do hết fuel, thiếu RAM hoặc timeout không được phát thành kháng thể. Với policy mới, máy nguồn cam kết hai tổng thời gian canary bằng Pedersen commitment. Ba range proof và phép kiểm cân bằng chứng minh `20 × thời_gian_mới ≤ 17 × thời_gian_cũ` với cả hai thời gian dương. Proof gắn với khóa tác giả và hai cấu hình cache. Bên nhận xác minh bằng `libsecp256k1-zkp` của `embit 0.8.0` trong tiến trình ngắn hạn. Hai số đo gốc ở lại máy phát. Tính trung thực của phép đo phụ thuộc vào máy phát, nên máy nhận vẫn cần canary cục bộ. Spore đời trước chỉ mang chữ ký được tiếp nhận cho cell hợp lệ, policy cần replay mới.

### File spore và máy độc lập

Đọc `GET /v1/genesis/spore` tại nguồn ra file JSON đuôi `.spore`. Trên máy đích, ghi danh khóa nguồn với Ring 3. Máy ngoại tuyến chỉ cần trường `key` và `ring`. Sau đó POST nội dung file tới `/v1/genesis/spore/import`. Máy Island thực hiện toàn bộ quá trình xác minh, tra CAS, giải policy và chạy cell tại chỗ. Trong Spore-Only, `/v1/genesis/spore/pull` nhận trường `key`, hoặc scheduler tự kéo từ nguồn đã ghim mỗi năm phút. Phiên bản cũ, nội dung bị sửa và chữ ký lạ đều bị từ chối. Policy nhận từ mạng vẫn qua Duyệt và canary tại đích.

## Kiểm chứng lại

```powershell
python -m pytest -q tests/test_genesis_anchor.py tests/test_genesis_protocol.py tests/test_genesis_evolution.py
python -m build --wheel --outdir dist
python -m pip install --force-reinstall --no-deps .\dist\chimera_tp-18.0.0-py3-none-any.whl
python -I scripts/verify_genesis.py --installed --full-window
python -I scripts/verify_genesis.py --installed --bulk
python scripts/verify_genesis_membership.py --installed --hold-seconds 90
```

Chạy phép đo trong môi trường đã cài extra `genesis`. Script sử dụng ba tiến trình loopback với thư mục tạm, chấm dứt hub chính, kiểm digest độc lập và quan sát hai cửa sổ canary thật. Bài đấu giá 100 tensor đo riêng chi phí bộ giải. Các trường `idle_rss_mib` và `rss_after_cell_mib` là working set toàn tiến trình do tiến trình ngoài đo. `sandbox_children_after_return` là số tiến trình con còn tồn tại. Bài membership riêng dùng một kernel đã cài, 99 đầu đáp HTTP dùng khóa và cổng riêng, cùng tiến trình đo bên ngoài. Nó kiểm liên tục số lease, đo RSS theo byte và trả lỗi nếu mẫu đạt 25.000.000 byte hoặc đổi hub mất từ 3 s. Bài `--bulk` gửi object ngẫu nhiên 1 MiB, kiểm quyền giữa hai project, chạy ba lượt WASM và đối chiếu từng byte qua HTTP. Các số RSS của hai bài đều đo ở tiến trình kernel.

## Biên bản kiểm chứng ngày 29/11/2026

Wheel `dist/chimera_tp-18.0.0-py3-none-any.whl` có **1.489.969 byte**, SHA-256 `aca4a94fdca502bcd9d8462cb63575f0908d01a4dab3c6f8934dee984e2a5f46`. `v29` là phiên bản giao thức. Lệnh `python -m build --wheel --outdir dist <cây-nguồn>` trả 0. Cây nguồn cô lập dùng `git archive 431b486` và phần thay đổi GENESIS từ working tree `3aaae2a2ce8b`. Cả 202 file Python trong wheel khớp byte với cây dựng. Trong số đó, 29 file runtime được đối chiếu trực tiếp với workspace. Bản Dashboard trong cây dựng chỉ lấy phần tích hợp GENESIS. Working tree còn có 50 dòng route `/v1/omega/quota/*` của công việc khác.

Hai môi trường cài cùng wheel, với PyNaCl 1.6.2, Wasmtime 51.0.0, httptools 0.7.1, psutil 7.2.2, embit 0.8.0 và CFFI 2.1.1. Trên Windows, một phép kiểm riêng cũng chạy được chữ ký, mã hóa hai chiều và cảm biến Win32 với PyNaCl 1.5.0 cùng CFFI 1.17.1. Ví dụ hợp đồng năm trường ở trên đã chạy từ gói cài và trả đúng digest.

| Phép đo từ wheel đã cài | Windows, Python 3.11.7 | Ubuntu WSL2, Python 3.12.3 |
|---|---:|---:|
| Từ tạo tiến trình đến sự kiện tensor, ba lần, ms | 255,93 / 331,33 / 281,69 | 340,63 / 440,44 / 730,65 |
| Từ tạo tiến trình đến khi đọc được tensor qua HTTP, ms | 293,78 / 363,05 / 307,85 | 796,34 / 463,67 / 786,70 |
| Từ tạo tiến trình đến khi đọc được status có danh tính, ms | 318,20 / 433,57 / 364,52 | 1.166,29 / 1.053,98 / 1.878,97 |
| Working set hoặc RSS lúc rảnh, MiB | 20,83–21,11 | 17,94–18,20 |
| Kernel sau khi chạy cell và replay, MiB | 21,64 | 19,27 |
| Worker còn sống sau khi trả kết quả | 0 | 0 |
| Chuyển hub sau khi dừng hub chính trong cụm ba tiến trình, ms | 2.405,79 | 2.991,06 |
| Đấu giá 100 tensor tổng hợp, P95 của 120 lượt, ms | 1,1963 | 0,4523 |
| Giảm thời gian replay trên workload đọc CAS lặp | 92,34% | 92,12% |
| Quan sát cửa sổ canary, s | 60,05 | 60,59 |
| RSS kernel cao nhất quan sát khi chạy ba cell với object 1 MiB, byte | 23.715.840 | 20.488.192 |
| RSS kernel sau bài 1 MiB, byte | 22.376.448 | 20.463.616 |

**Khởi động.** Trên Linux, CLI đo và phát tensor trước khi nạp các gói của anchor. Sáu lần phát tensor ở bảng đều dưới 800 ms. Gọi trực tiếp console script thêm một lần cho kết quả 347,56 ms trên Windows và 417,76 ms trên WSL2. Lần dựng ngay trước khi sửa tương thích PyNaCl 1.5.0 có một lượt WSL2 mất 1.173,70 ms mới đọc được tensor qua HTTP. Lần kiểm trước nữa ghi nhận 1.930,93 ms. Thời điểm phát tensor, mở HTTP và hoàn tất danh tính là ba mốc khác nhau.

**Canary.** Mỗi hệ điều hành có một nút giữ biến thể sau 20 cặp đọc thật và một nút tự hoàn tác vì thiếu mẫu. Mức giảm trên 92% trong bảng thuộc workload đọc CAS lặp. Spore chỉ công bố bằng chứng vượt ngưỡng 15%.

**Tải dữ liệu.** Phép đo Windows trước khi đổi đường truyền CAS và IPC ghi nhận đỉnh 30.822.400 byte khi xử lý 1 MiB. Trên bản bàn giao, ba lượt thực thi ở cả hai hệ đều trả đúng BLAKE2s. Byte đọc lại qua HTTP khớp đầu vào và số worker còn sống bằng 0. Trần 25 MB dùng 25.000.000 byte thập phân. Các số liệu là mẫu RSS của kernel. Worker Wasmtime, trình giải mã upload và tiến trình kiểm proof có bộ nhớ riêng trong thời gian chạy.

### 100 danh tính

Trong mỗi hệ điều hành, một kernel độc lập liên lạc qua TCP/HTTP với 99 đầu đáp có khóa Ed25519, khóa phiên và cổng riêng. Các đầu đáp chạy chung trong tiến trình kiểm thử. Sau ghi danh, bài thử giữ tất cả lease liên tục 90 s, ngắt đầu đáp giữ vai trò hub chính rồi kiểm tra danh tính hub kế nhiệm.

| Membership từ wheel | Windows | Ubuntu WSL2 |
|---|---:|---:|
| Ít nhất bao nhiêu danh tính online trong 90 s | 100 | 100 |
| Hội tụ sau lần ghi danh cuối, ms | 62,00 | 1.022,94 |
| Hub dự phòng tiếp quản, ms | 1.734,00 | 1.982,63 |
| Số mẫu RSS | 688 | 775 |
| Mẫu RSS cao nhất của observer, byte | 24.788.992 | 22.392.832 |

Ở bản trước tối ưu, cùng bài kiểm với thời gian giữ lease 40 s trên Windows ghi nhận 26.853.376 byte. Bản giao dùng chung runtime CFFI cho cảm biến Win32 và libsodium, thu hồi challenge sau mỗi phản hồi, gom nonce đầu vào theo giây hết hạn và chỉ đọc cấu hình vault khi chọn vị trí CAS.

### Hồi quy, giao diện và phạm vi

- **Windows.** 56 test đạt, 27 subtest đạt và 3 test chỉ dành cho Linux được bỏ qua. Bộ kiểm gồm chia năm shard, xác minh đồng thời bằng cell ở máy gửi, thử máy khác khi mất nút, phạm vi project, chữ ký, phát lại sau khởi động, gói CAS hỏng, giới hạn sandbox, spore và endpoint của anchor.
- **Ubuntu WSL2.** 26 test đạt, 27 subtest đạt và 2 test nhận WASM từ xa được bỏ qua. Khi chạy `peer_guard.assess` với endpoint sức khỏe loopback đang hoạt động, máy trả `telemetry_unavailable` với lý do `CPU temperature sensor unavailable`. Hai test nhận việc có thể bật bằng `CHIMERA_TEST_PROVISIONED_GUARD=1` trên Linux có đủ cảm biến, cgroup và tài nguyên theo policy. Toàn bộ bước xác minh trước khi thực thi ở máy nhận vẫn có hiệu lực.
- **Dashboard.** Edge Chromium kiểm Dashboard đóng gói từ wheel trên anchor thật ở 1440×900, 1366×768 và 390×844. Đề xuất có bằng chứng hiển thị `≥15%`, Duyệt chuyển sang canary và Hủy đóng đề xuất. Mỗi kích thước đều có độ tràn ngang 0 px. Trình duyệt ghi nhận 0 lỗi JavaScript. Anchor đầy đủ dùng 40,18 MiB trước và 41,23 MiB ngay sau khi khởi tạo GENESIS. `build_packed_dashboard.py --check`, Ruff và `git diff --check` đều trả 0.
- **Phạm vi.** Ba giai đoạn đã được cài thử và đo trên loopback Windows và Ubuntu WSL2. Phiên bản này nhận cell ABI 1 dạng WASM và tự thử các kích thước cache Mirage. Những chức năng v28 như Bifrost và Continuum dùng triển khai gốc. Chạy ứng dụng native AutoCAD/Docker, triển khai lên `svhome`, nghiệm thu macOS/Android, LAN/WAN vật lý và 100 daemon đầy đủ là các hạng mục còn mở. Giới hạn RAM đã đo áp dụng cho những tải nêu trong biên bản. Hiện chưa có bằng chứng về trần RSS cho mọi tổ hợp tải dài hạn.
