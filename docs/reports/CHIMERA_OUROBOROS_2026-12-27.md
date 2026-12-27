# CHIMERA-OUROBOROS · Phần XXXIX · Báo cáo Lab ngày 27/12/2026

**Bảy nhánh chạy được ở máy Windows. Giữ trạng thái Lab, chưa tự kích hoạt.** Hai ứng viên đáng thử tiếp trên công việc thật là Fleet và Endocrine. Chúng đã bàn giao được quyết định có kiểm tra phiên bản tệp và điều chỉnh được số lượt suy luận. Chưa có số đo độc lập về số token tiết kiệm, tỷ lệ trúng cache của nhà cung cấp hoặc tỷ lệ sửa đúng lỗi.

[Biên nhận bảy thí nghiệm](CHIMERA_OUROBOROS_2026-12-27_lab.json) · [Biên nhận GTX 1650](CHIMERA_OUROBOROS_2026-12-27_cuda.json) · [Mã nguồn](../../chimera_tp/platform/frontier/ouroboros/) · [Kho ý tưởng](../MOONSHOT_VAULT.md)

## Phạm vi và bằng chứng

Mã nền ở `2f0386f66626`, nhánh `codex/workstation-integration-20261127`, `chimera_tp.__version__ = 18.0.0`. Máy chạy Windows build 29683, Python 3.11.7, NumPy 1.26.4 và NVIDIA GeForce GTX 1650 4 GiB, driver 621.01. Môi trường GPU tách riêng dùng PyTorch 2.7.1+cu126 và Transformers 4.57.6. Phiên bản của gói chính được giữ nguyên. Phần XXVIII trong kho đã thuộc về Mnemosyne nên phần mới dùng số XXXIX.

LastKV gốc dùng lịch sử tầng cuối của các chunk đã xong. Các tầng vẫn tính attention nhân quả trong chunk hiện tại và có thể pha KV riêng của chunk liền trước. Sau khi hoàn thành các chunk đều nhau, số vị trí KV lưu lâu dài là `T + (L − 1)C` trên tổng `LT`, với T là chiều dài, L số tầng và C kích thước chunk. Tỷ lệ này loại trừ bộ đệm tạm. [Mô tả của nhóm tác giả](https://zefancai.com/LastKV.github.io/) · [Mã inference ở commit đã chạy](https://github.com/Zefan-Cai/LastKV/blob/cbc0bf67448540050bbf48fada0d87b25bc0ad9c/llm/src/lastkv/llm/modeling.py)

Lặp trên cùng chunk, điều chỉnh hệ số trộn bằng hormone và trộn các nhánh là giả thuyết của Lab. Máy thử không có checkpoint LastKV 3B. Worker kiểm tra SHA-256 ba tệp Python của LastKV ở commit `cbc0bf67448540050bbf48fada0d87b25bc0ad9c`. Phép thử GPU chạy đúng mã đó với cấu hình nhỏ và trọng số khởi tạo cố định. Kho 8B công khai mô tả trọng số BF16 khoảng 16 GB. [Thẻ checkpoint của tác giả](https://huggingface.co/ZefanCai/LastKV-LLM-8B-Base)

Các phép đo CPU có một lần làm nóng và bảy mẫu cho từng đường có trường `ms`. GPU làm nóng một lượt, đồng bộ CUDA rồi đo năm mẫu cho mỗi chế độ. Các thử nghiệm vận chuyển và khôi phục trả kết quả của một lần chạy. Không gộp thời gian CPU và GPU. Đây là biên nhận cục bộ, chưa có chữ ký Shadow.

## 1. Crystal và giới hạn vòng lặp

[crystal.py](../../chimera_tp/platform/frontier/ouroboros/crystal.py) giữ vị trí RoPE cố định qua các lượt. Tầng đầu trộn K và V của chính vị trí đó với tầng cuối lượt trước. Mỗi chunk chỉ nối vào lịch sử một lần. Điều kiện dừng là căn bậc hai của tổng bình phương mọi phần tử thay đổi ở cả K và V, với ngưỡng tuyệt đối `10⁻⁵`. Có phân biệt dừng do hội tụ, hết lượt, hết thời gian và chỉ chạy một lượt.

Bản NumPy dùng 96 vị trí, chiều 16, 24 tầng, chia 3 chunk, mỗi chunk 32 vị trí. Mô hình một lượt mất 18,5776 ms. Khi `α = 0,2`, ba chunk lần lượt dùng 6, 4 và 4 lượt, tổng cộng 336 lần gọi tầng, trung vị 92,5358 ms. Sai số cuối xấp xỉ 6,27 × 10⁻⁶, 7,32 × 10⁻⁶ và 6,00 × 10⁻⁶. Bộ KV giữ lại có 106.496 byte so với 294.912 byte theo cách lưu đủ từng tầng, giảm 2,77 lần cho mẫu này. Các số đó chỉ đếm payload KV.

[upstream.py](../../chimera_tp/platform/frontier/ouroboros/upstream.py) chạy trên backbone LastKV 905.120 tham số, 24 tầng, 4 đầu truy vấn, 2 đầu KV, 32 token đầu vào. Worker chặn K sau RoPE và chuẩn hóa, V ở phép chiếu trước khi đổi trục. Mỗi lượt khởi tạo cache mới, bỏ các hook kể cả khi lệnh bị ngắt. Worker không gọi đầu dự đoán từ vựng.

* Một lượt có trung vị **67,29 ms**, đỉnh cấp phát PyTorch 12.508.160 byte.
* Mười lượt có trung vị **704,26 ms**, khoảng 568,08–898,16 ms. Tổng 240 lần gọi tầng, đầu ra 0 token. Đỉnh cấp phát PyTorch 12.516.864 byte, tăng **8.704 byte**. KV trả về đều có 8.192 byte.
* Sai số giảm từ 10,4544 xuống **1,0117 × 10⁻⁵**, còn lớn hơn ngưỡng. `stop=limit` là kết quả đúng. Trường `ok` trong biên nhận xác nhận phép chạy và sai số attention nằm trong giới hạn, không xác nhận việc lặp đã hội tụ.

Mười lượt chậm khoảng 10,47 lần. Không có kết luận về khả năng suy luận, 240 tầng độc lập, độ chính xác 3B, tổng VRAM bằng không hay lợi ích khi ghép EAGLE. Có thể đặt `--budget-ms` cho từng mẫu. Giới hạn được kiểm tra giữa các lượt nên một lượt đang xử lý có thể vượt mốc. Việc tự khởi chạy khi dịch vụ khác đang stream chưa được bật.

## 2. Attention xoay trực giao

[attention.py](../../chimera_tp/platform/frontier/ouroboros/attention.py) sinh hai cơ sở trực giao riêng cho từng khối. Truy vấn và khóa cùng dùng một cơ sở. Mỗi khối trả trung bình có trọng số và log tổng hàm mũ. Giải xoay giá trị trước khi ghép các khối bằng log-sum-exp bảo toàn chuẩn hóa trên toàn chuỗi, kể cả khối cuối ngắn.

Trên CPU với 96 khóa, bốn truy vấn, chiều 16, khối 31, trung vị trực tiếp 0,0205 ms và có xoay 0,7766 ms. Sai số tuyệt đối lớn nhất 1,63 × 10⁻⁷. Khôi phục được cả ba cặp từ ba mảnh GF(256) khi yêu cầu hai mảnh. Trên GTX, 4 truy vấn × 131.072 khóa × chiều 32, chia 32 khối. Phép thử mất **152,65 ms** gồm xoay CPU, chuyển dữ liệu, nhân attention trên GPU và gộp CPU. Sai số tuyệt đối lớn nhất **1,30 × 10⁻⁸** so với NumPy trực tiếp. Đây là một đầu attention trên dữ liệu tổng hợp.

**Giới hạn bảo mật.** Phép xoay duy trì tích vô hướng, vì vậy máy tính attention quan sát được điểm số và quan hệ hình học. Seed cố định chỉ dùng để tái lập thử nghiệm. Không dùng phép xoay như cơ chế bảo mật, không gửi dữ liệu lên Colab. Kiểm SHA-256 phát hiện sai lệch so với mã tham chiếu đã biết, không xác thực người gửi.

## 3. Hợp nhất và đồng bộ

[sync.py](../../chimera_tp/platform/frontier/ouroboros/sync.py) yêu cầu cùng mã mô hình, định danh căn chỉnh, kích thước và kiểu số. Bên gọi chịu trách nhiệm tạo định danh đúng cho token, vị trí RoPE và cách bố trí các đầu. Dùng điểm `(đạt + 1)/(đạt + trượt + 2)` rồi chuẩn hóa tổng. Bộ chứng cứ giả lập 9/0, 6/3, 2/7 cho trọng số 0,50, 0,35, 0,15. Đây là phép trộn số, chưa đánh giá tri thức kế thừa từ các nhánh.

Slepian-Wolf dùng bộ mã của `legacy/omega_storage.py`. Mỗi dải có tối đa 250 khối 256 byte. Bên gửi chỉ cần dữ liệu mới. Bên nhận kiểm chiều dài, giới hạn, từng dải và SHA-256 tổng trước khi trả kết quả. Hai vị trí float32 thay đổi cho gói **1.149 byte** so với **12.301 byte**, giảm 90,66%. Trung vị mã hóa 0,0276 ms và giải mã 0,3417 ms. Khi dữ liệu nền khác dày, bộ nhận báo `FullStateRequired`. Không có phép đo RTT và không giả định đổi vài dòng nguồn luôn dẫn tới KV thưa.

## 4. Fleet, NIXL và Mnemosyne

[fleet.py](../../chimera_tp/platform/frontier/ouroboros/fleet.py) lưu quyết định, môi trường, mã tham chiếu lease, băm nội dung tệp, mã bản trước, thay đổi gần nhất và VSA 10.016 bit vào bản ghi LKV0. Ghi tệp tạm hoàn chỉnh rồi tạo hard link theo SHA-256 để hai bên ghi trùng không thay thế nhau. Dùng thư mục riêng trên hệ thống tệp hỗ trợ hard link. ID lease do bên gọi cung cấp, không tự cấp quyền sửa tệp.

Bản ghi thử 1.465 byte, tín hiệu NXLR 93 byte. Năm đối tượng đọc cùng tiến trình hoàn tất kiểm tra trong 3,1628 ms trung vị cho cả năm. Bài test riêng chạy ba tiến trình qua `seal`, `feedback`, `attend`. Nội dung phản hồi 44 byte. Lặp lại cùng phản hồi không ghi thêm. Phản hồi nhận ba định danh ASCII, giới hạn phần JSON ở 200 byte, giữ hash của bằng chứng và trả tối đa tám mục gần nhất ngoài tiền tố cố định. Số token thực phụ thuộc tokenizer. NIXL chỉ chuyển mã tham chiếu. Tệp LKV0 chứa văn bản rõ nên cần đặt trong thư mục riêng được bảo vệ.

Noosphere giữ chỉ mục quyết định. Cùng lần kiểm tra này phát hiện khóa cache phản hồi phụ bỏ sót ngân sách, chỉ dẫn hệ thống và phần giữa yêu cầu. Phiên bản mới phân biệt đủ các trường, giữ trần 1.800 token. Bài cũ yêu cầu chấp nhận 3.200 trái với trần có sẵn. Đã kiểm cả 1.800, 1.801 và 3.200, đổi ngân sách hai chiều, đổi chỉ dẫn và hai nội dung có cùng đầu cuối. Không dùng tài khoản Gemini hay Codex thật, không truyền gradient, chưa đo tỷ lệ trúng cache của dịch vụ.

## 5. Điều tiết theo ENDO

[policy.py](../../chimera_tp/platform/frontier/ouroboros/policy.py) dùng bộ đọc ENDO 32 byte ở offset 32 trong NXLR, có CRC. Mẫu nguyên vẹn cho thời gian đọc kèm quyết định 234,5 µs trung vị. Riêng chọn chính sách 5,3 µs. Mẫu này bao gồm mở và đóng mmap nên chưa đạt mục tiêu dưới 2 µs.

Thứ tự ưu tiên do Lab chọn, cần hiệu chỉnh trước khi áp dụng rộng.

1. Thiếu khối hợp lệ hoặc mức ngoài giới hạn dùng một lượt, `α = 1`. Áp lực tài nguyên, adrenaline từ 0,8 hoặc nhiệt peer từ 65 °C cùng chọn một lượt.
2. Surprise từ 0,9 hoặc cortisol hay cytokine từ 0,8 cho phép tối đa 15 lượt, `α = 0,2`, chunk 4.096.
3. Melatonin từ 0,8 và thời gian rảnh ít nhất 900 s cho phép hợp nhất phổ theo yêu cầu. Không tạo tác vụ ban đêm tự động.
4. Cả dopamine và oxytocin từ 0,75 cho chunk 8.192, từ 0,9 cho 16.384. Mặc định 4.096. Cửa sổ văn bản Mnemosyne dùng quy đổi bảo thủ 4 byte mỗi ký tự. Worker upstream kiểm riêng trần chunk của mô hình.

Vòng máy thật có header NXLR và 262.208 byte. Khi khảo sát, vùng ENDO bắt đầu bằng bốn byte 0 nên `policy` trả `invalid_magic` và mã thoát 1. Không ghi đè vòng thật. Nguồn có CRC hợp lệ vẫn có thể cũ vì vùng này không có dấu thời gian. Không dùng chính sách này để cho phép offload.

## 6. LastPage

[lastpage.py](../../chimera_tp/platform/frontier/ouroboros/lastpage.py) giữ nguyên dữ liệu đang làm việc. Vùng chuyển tiếp giữ tệp có liên hệ Stigmergy trong ngân sách và nén phần còn lại bằng Autophagy. Vùng lạnh chỉ bỏ bản sao khi đọc được đúng dữ liệu từ kho theo mã băm. Nguồn lỗi giữ lại bản có thể phục hồi. Chuyển tiêu điểm bị từ chối nếu dữ liệu phục hồi sai.

Mẫu có 116.288 byte trong kho nền, giữ thêm 1.355 byte payload trong ba vùng sau khi chuyển. Trong đó 512 byte đang hoạt động, 843 byte chuyển tiếp và 0 byte payload lạnh. Kết quả không tính metadata Python và không thể quy đổi thành lượng RAM hệ điều hành đã thu hồi. Đã phục hồi nguyên vẹn. Không can thiệp Chrome, AutoCAD, IPC, pagefile hay tài liệu đang mở.

## 7. Spore và sai số khôi phục

[spectral.py](../../chimera_tp/platform/frontier/ouroboros/spectral.py) gộp 128 hàng một lần, giữ 1.024 ô từ 131.072 vị trí chiều 16 cho mỗi K và V. SVD hạng 8, trải Hadamard, thử bốn cặp nhiễu đối dấu, lượng tử hóa dấu kèm biên độ từng hàng và chọn PPM bậc hai khi nhỏ hơn bản thô. Soul thử nghiệm ghi biên nhận, NIXL nhận mã băm. Bên gọi lưu chính gói seed.

Tín hiệu trơn 16.777.216 byte cho gói 5.939 byte. Sai số L2 tương đối trên dữ liệu ban đầu là **52,69%**, còn trên nhiễu ngẫu nhiên là **99,92%**. Giữ đủ năng lượng SVD của các ô đã gộp vẫn làm mất chi tiết bên trong từng ô và độ lớn từng hệ số. Gói này chỉ phù hợp để nghiên cứu tóm lược mất mát.

[spore.py](../../chimera_tp/platform/frontier/ouroboros/spore.py) dùng 12 đoạn, mỗi đoạn 6 khung cần 4. Sau khi bỏ khung 0 và 4 của từng đoạn, 48/72 khung phục hồi gói đúng SHA-256. Tổng đường truyền 13.752 byte, thời lượng danh định 91,68 giây ở 1.200 bit/s. Đã kiểm vòng PCM 48 kHz trong RAM, không qua loa và mic. Từng đoạn cần đủ bốn khung độc lập. Mất một phần ba tập trung ở một đoạn có thể làm hỏng phiên.

Với QR, mẫu mặc định ban đầu đọc được 65/72 ảnh. Bước `verified_qr` thử lần lượt tối đa tám mặt nạ chuẩn và yêu cầu giải mã trùng khớp. Đã đọc lại **72/72** ảnh bằng OpenCV 4.12.0 với qrcode 8.2 và Pillow 10.2.0, sau đó bỏ hai khung mỗi đoạn và phục hồi đúng gói. Chưa thử camera điện thoại, tốc độ 30 FPS hoặc PWA giới hạn 16 KB.

## Nghiệm thu và cách chạy lại

Những bài thử này chạy cục bộ. Thư mục môi trường CUDA tạm và mã nguồn LastKV nằm ngoài repo. Nếu Windows đã dọn thư mục tạm, dùng các lệnh bên dưới để tạo lại. Không cần cài môi trường GPU để chạy bảy thí nghiệm NumPy.

Các thay đổi nằm trong `chimera_tp/platform/frontier/ouroboros/`, đăng ký lệnh ở `chimera_tp/cli.py` và hai thao tác đọc trong `chimera_tp/platform/frontier/engine.py`. `platform/mnemosyne.py` thêm truy vấn phản hồi theo luồng, `platform/noosphere_organism.py` sửa khóa cache. `pyproject.toml` khai báo NumPy dưới extra `ouroboros`. Các lệnh daemon và xem trạng thái không cần gói tính toán.

### Bản dựng và thử nghiệm

* `uv build --wheel` với uv 0.10.12 trả 0. Bản Windows x64 nằm ở `dist/ouroboros-lab-20261227/chimera_tp-18.0.0-py3-none-win_amd64.whl` trong thư mục làm việc. SHA-256 là `5fe4a19ccd570410071d142ad3e40c94f50667e022a092032baa00dc6803926f`. Wheel dài 8.377.310 byte, chứa trạng thái cây làm việc lúc build, kể cả các thay đổi đã có từ trước. Không coi đây là bản phát hành từ một commit sạch. Setuptools cảnh báo cách khai báo `project.license` hiện tại đã cũ.
* Cài wheel vào thư mục tách biệt bằng `uv pip install --offline --no-deps --target`. So sánh 16 tệp Python với nguồn đều trùng từng byte. Chạy `python -I` với thư mục làm việc ngoài repo, dùng môi trường đã có NumPy, bảy kết quả đều `ok=true`. Khi môi trường chỉ có gói lõi, `status` vẫn chạy còn `bench` cần thêm NumPy.
* `python -m pytest` trả 0 cho 99 kiểm thử và 4 kiểm thử con trong 74,10 s ở lần cuối. Lần đầu gộp hồi quy chạm giới hạn 180 s. Tách bộ test, kiểm lại ca HTTP Mnemosyne, sửa khóa cache và cập nhật kiểm tra ngưỡng Noosphere, rồi chạy chung lại thành công. Không có thay đổi tăng ngưỡng. Nhóm LastKV dùng môi trường riêng trả 0 cho 15 kiểm thử trong 22,80 s, gồm 5 ca tích hợp và 10 ca của tác giả. Tổng 114 kiểm thử và 4 kiểm thử con trong các nhóm đã nêu. Chưa chạy toàn bộ kho.
* `ruff check` đạt cho gói mới, ba tệp kiểm thử mới và tệp test Noosphere. `git diff --check` trả 0 trên các tệp đã theo dõi được sửa. Git báo chuyển LF sang CRLF theo cấu hình Windows.
* Daemon thử nghiệm dùng `127.0.0.1` và cổng ngẫu nhiên. POST `/v1/frontier/dispatch` với `{"action":"ouroboros_status"}` và `{"action":"ouroboros_policy"}` đều trả 200. Vòng ENDO riêng có adrenaline 0,99 trả `pressure`. Working set từ 40,77 lên 41,52 MiB, đỉnh quan sát 41,68 MiB. Cả NumPy, PyTorch và Transformers đều vắng mặt trong tiến trình này. Đây là kiểm tra ngắn, không bảo đảm bộ nhớ dài hạn. Phiên daemon đang phục vụ trên cổng 9780 không được thay thế.
* Biên nhận CPU có SHA-256 `a95b2816158ffa144ebf172753ec1200a57eaffd0a623e5d2975d90b51e6c243`. Biên nhận GPU có SHA-256 `fe38bec4ac666ddbb5b482ad38cc24bd92c7c12f2323d9af39ca1f4fc7d1fec9`. Kết quả QR raster là phép kiểm tra bổ sung trong test, tệp CPU lưu kết quả kênh QR dạng văn bản và PCM.

### PowerShell từ gốc repo

Chạy các lệnh sau với Python 3.11 có NumPy. `--output` tạo tệp mới, từ chối ghi đè. Mã thoát 1 ở lệnh `policy` biểu thị quan sát không hợp lệ. Đọc trường `error` trước khi quyết định dùng kế hoạch.

```powershell
python -m chimera_tp ouroboros status
python -m chimera_tp ouroboros policy
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
python -m chimera_tp ouroboros bench --repeats 7
uv build --wheel
```

Để tái lập với môi trường độc lập, các lệnh bên dưới tạo thư mục mới dưới TEMP. Môi trường GPU cần tải các phụ thuộc lớn. Không có bước tải trọng số tự động.

```powershell
$lab = Join-Path $env:TEMP ("ouroboros-" + [guid]::NewGuid().ToString("N"))
$src = Join-Path $lab "LastKV"
$venv = Join-Path $lab "venv"
$py = Join-Path $venv "Scripts/python.exe"
uv venv --python 3.11 $venv
uv pip install --python $py "numpy==1.26.4" pytest psutil "qrcode==8.2" "Pillow==10.2.0" "opencv-python-headless==4.11.0.86"
git init $src
git -C $src fetch --depth=1 https://github.com/Zefan-Cai/LastKV.git cbc0bf67448540050bbf48fada0d87b25bc0ad9c
git -C $src restore --source=FETCH_HEAD --worktree -- llm/src llm/tests
uv pip install --python $py "torch==2.7.1+cu126" --index-url https://download.pytorch.org/whl/cu126
uv pip install --python $py "transformers==4.57.6"
$env:PYTHONPATH = Join-Path $src "llm/src"
$env:HF_HUB_OFFLINE = "1"
& $py -m chimera_tp ouroboros upstream --device cuda --repeats 5
& $py -m pytest -q tests/test_ouroboros_upstream.py (Join-Path $src "llm/tests/test_llm_inference.py")
```

Môi trường tái lập ghim OpenCV headless 4.11.0.86 cùng NumPy 1.26.4. Phép thử QR toàn chuỗi cũng đạt với bộ này. Trong phiên nghiệm thu, bản OpenCV nạp từ máy chính là 4.12.0.

Làm việc với checkpoint riêng bằng `--checkpoint` trỏ tới thư mục safetensors cục bộ và `--ids` theo sau là các token số nguyên của đúng tokenizer. Giới hạn một chunk, không padding. Kiểm tra trước dung lượng RAM và VRAM. Nếu chỉ cần đo thời gian chờ giữa các lượt, dùng `--budget-ms 500`. Nếu dùng dữ liệu hormone, thêm `--ring` với đường dẫn NXLR. Khi chỉ định vòng hoặc ngân sách, lệnh bỏ phép thử attention dài độc lập.

```powershell
python -m pytest -q --tb=short `
    tests/test_tala_frontier.py tests/test_frontier_evolution.py `
    tests/test_frontier_rc2_polish.py tests/test_mnemosyne_unified.py `
    tests/test_bios_physio.py tests/test_noosphere_organism.py tests/test_v27_spore_dna.py `
    tests/test_ouroboros_numeric.py tests/test_ouroboros_platform.py
```

### Bàn giao cục bộ giữa các worker

Ví dụ lấy một quyết định ngắn, kiểm phiên bản `pyproject.toml` rồi ghi một phản hồi có bằng chứng. Thay mã lease trong ví dụ bằng mã bên cấp lease đã phát khi dùng thực tế. Không cung cấp bí mật trong văn bản quyết định hoặc diff.

```powershell
$store = Join-Path $env:TEMP ("fleet-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $store | Out-Null
$decision = Join-Path $store "decision.txt"
Set-Content -Path $decision -Value "Load NumPy only in the Lab worker." -Encoding ascii
$record = python -m chimera_tp ouroboros seal --store $store --decision $decision `
    --environment py311 --lease fixture pyproject.toml | ConvertFrom-Json
python -m chimera_tp ouroboros feedback --store $store $record.sha256 `
    --assumption numeric --observed optional --patch lazy-import --evidence pyproject.toml
python -m chimera_tp ouroboros attend --store $store $record.sha256
```

### Điều kiện đánh giá tiếp

Ưu tiên chạy Fleet và Endocrine ở chế độ quan sát trên cùng bộ tác vụ có đối chứng, đo tỷ lệ sửa đúng, chi phí token thực, thời gian chờ, P95 dịch vụ và tải máy. Giữ riêng nhóm lỗi cache cũ, CRC sai và dữ liệu hormone mất. Đánh giá một lượt so với nhiều lượt trên cùng checkpoint đã huấn luyện trước khi kết luận về chất lượng. Đối với Spore, đo sai số đầu ra attention và khả năng khôi phục tác vụ sau khi chuyển qua thiết bị thật. Mọi tác vụ gửi đến peer vẫn cần quy trình admission và peer guard hiện hành.

Bản đo nền này kết thúc trước lần chạy Colab và triển khai hai nút. [Báo cáo 18.2.0](CHIMERA_18_2.md) ghi kết quả tiếp theo.
