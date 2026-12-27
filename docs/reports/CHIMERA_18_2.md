# CHIMERA-TP 18.2.0 · Ouroboros và lựa chọn ngữ cảnh

**Bản r139 giữ một lượt suy luận khi phục vụ và cho phép so sánh cách đọc mã theo từng tác vụ.** Bốn đoạn đầu tệp chứa nhiều đường phụ thuộc đầy đủ hơn trong cả sáu nhóm đã thử. Chất lượng sửa lỗi và mức tiết kiệm token còn cần đo riêng. Đường tự động không cấp GPU và không tự chuyển tài khoản.

## Hai nút đã chuyển phiên bản

**Windows và svhome đang phục vụ 18.2.0 từ commit [0f7cf33](https://github.com/uyenthudao2410-code/chimera-tp/commit/0f7cf33672ad1b36b815ebc120a04b19bd9e72f8).** Kiểm tra ngày 27/12/2026 lúc 22 giờ 11 phút, UTC+7. [Biên bản sau chuyển phiên bản](CHIMERA_18_2_r139_live.json) ghi epoch, hash manifest, phiên bản dự phòng và các mẫu RSS. Đây là kết quả tại thời điểm kiểm tra, chưa có theo dõi đủ 24 giờ.

* Windows chạy `ChimeraHyperDashboard` bằng Task Scheduler. Tác vụ ở trạng thái Running và được bật. Kiểm tra cuối ghi RSS 34,05 MiB. Một lần kiểm tra trước đó ghi 58,32 MiB.
* `svhome` chạy `chimera-hyper-daemon.service` qua systemd ở trạng thái active, enabled, số lần tự khởi động lại bằng 0. Kiểm tra cuối ghi RSS 56,22 MiB. Bước chuẩn bị ban đầu từ thư mục làm việc có thêm `bin/chimera-hook.pdb`, bị từ chối với `source_changed`. Bản xuất sạch từ Git qua được kiểm tra. Giữ nguyên thư mục làm việc và các tệp riêng của máy chủ.
* Cả hai nút đều có sáu công cụ MCP, watcher báo `clean=true` khi gọi `--audit-only`, không có phát hiện và không cần hoàn tác. Mỗi nút chạy ba cặp đọc trực tiếp qua HTTP trên repo tạm, từ 0 lên 1 đường đủ với bốn đoạn. Kiểm tra phiên bản, PID trước và sau, số công cụ, bộ nhớ, trạng thái Colab và giới hạn suy luận.
* Trên Windows, một lượt `verify` sạch có biên nhận ổn định đã tạo bài học. Cùng đầu vào lấy từ cache không tạo bài học. Đổi đầu vào trong cùng cuộc trò chuyện đã đưa cách chọn đường đầy đủ lên trước. Cuộc trò chuyện khác không nhận gợi ý. Kiểm thử cố ý làm sai trả mã 1 và không tạo bài học.

Ở lần kiểm tra đầu, cả hai header NIXL đều đúng định dạng và vùng 32 byte dành cho ENDO còn trống. Đọc `GET /v1/bios/hormones` trên từng daemon khởi tạo vùng đó bằng cơ chế sẵn có. Không đặt mức hormone thủ công. CRC đã hợp lệ, chính sách chuyển từ HTTP 400 với `invalid_magic` và phương án dự phòng một lượt sang HTTP 200 với `baseline`. Trạng thái này phản ánh giá trị khởi tạo của BIOS. Nó không chứng minh một cảm biến luôn cập nhật. Nếu vùng tín hiệu mất sau khởi động lại, phải phân biệt vùng trống với dữ liệu đang có nhưng CRC sai trước khi khởi tạo.

### Kiểm tra lại sau khi khởi động

Chạy trong checkout cùng phiên bản trên mỗi máy. Có thể thay `python` bằng `python3` trên Linux. Lệnh đầu chỉ đọc trạng thái và thử đọc mã trong repo tạm. Phải xem cả `policy_http` và `signal_error`. Giá trị 400 kèm `unavailable` cho biết đang dùng phương án dự phòng, dù phép kiểm giới hạn một lượt vẫn đạt.

```shell
python -B scripts/check_ouroboros_live.py --epoch infra_r139_20261227_ouro_9328d70d73e3
python -B scripts/chimera_release_watcher.py --audit-only
```

Nếu phải quay lại, dùng `ReleaseConductor.verify_standby` trên epoch dự phòng của đúng máy rồi `write_desired_manifest` với `verify_first=True`. Trên Linux, systemd theo dõi tệp đích. Trên Windows, chạy `python -B scripts/chimera_release_watcher.py --converge`. Xác minh lại beacon và biên nhận. Hai bản dự phòng 18.0.0 đều đã qua kiểm tra trước khi nâng cấp.

## Kết quả kiểm thử và giới hạn

* Bản cài Windows cuối dùng `python -I -m pytest --import-mode=importlib`, đạt **88 kiểm thử và 2 kiểm thử con**, mã 0. Kiểm tra sau triển khai chạy trên daemon thật. Có kiểm tra mã băm sai, khóa xác minh sai và dữ liệu đã thay đổi.
* Lượt rộng trên bản ứng viên gồm 27 tệp trả mã 1 với **487 đạt, 2 lỗi, 5 bỏ qua, 45 kiểm thử con đạt**. Ca khôi phục Spore mất 3.399,35 ms khi máy có tải, vượt giới hạn 3.000 ms. Ca này đạt khi chạy lại riêng, thời gian phần gọi 0,51 giây. Nhóm 103 kiểm thử có ca này cũng đạt. Không tăng giới hạn. Hiệu năng khi máy bận còn biến động.
* Lỗi còn lại ở phép kiểm wheel khi thiếu thư viện native. Trong chế độ kiểm tra đầy đủ, mã cũ đọc kết quả của một phép thử chưa chạy. Đã thống nhất phép kiểm cho cả hai loại wheel, bao gồm PPM. Nhóm đóng gói và phát hành chạy lại đạt **152 kiểm thử, 1 bỏ qua** cần symlink Linux, mã 0. Các nhóm có giao nhau, không cộng số lượng. Chưa chạy lại liền một lượt cả 27 tệp sau sửa cuối và chưa kiểm toàn bộ repo.
* `svhome` dùng Python 3.14.4 với `peer_guard` và giới hạn bộ nhớ 512 MiB cho tiến trình thử. 20 kiểm thử unittest đạt. Lần đầu thiếu `scripts/verify_release_store.py` trong gói tạm, năm ca không nhập được mô-đun. Bổ sung đúng bản từ Git rồi chạy lại đủ **140/140** bằng pytest 9.2.0. Hai ca riêng về phân biệt chữ hoa thường và symlink đều đạt. Cùng với ba ca Linux trong nhóm 20, đã kiểm các trường hợp Windows bỏ qua.
* Môi trường LastKV dùng mã upstream đã ghim, đạt **16/16** ở lần đối chiếu. Bộ cài và mã chạy Colab được xác minh riêng. Thư viện số và công cụ Colab giữ ngoài đường khởi động daemon. Không gửi tệp mã nguồn riêng tư hoặc nhật ký đăng nhập lên GitHub.

[Hướng dẫn CLI và MCP](../OUROBOROS.md) · [Kết quả trên bảy nhánh](CHIMERA_18_2_r139_lab.json) · [Đối chiếu gói cài](CHIMERA_18_2_r139_verified.json) · [Bối cảnh của bảy thí nghiệm](CHIMERA_OUROBOROS_2026-12-27.md)

## Phạm vi phát hành

Ngày 27/12/2026. Mã nền `2f0386f6662666a5d508a44c8a032390ea4e9887`. Khi đối chiếu hai thư mục đang phục vụ, cả hai cùng có `immortal_relay.py` mang SHA-256 `1671eb04de9374d76f6258f338eb061321b289f414e4f4dd1f6f1e73f8e14e82`. Commit `9e786b0fea54` đưa bản đang vận hành này vào Git cùng kiểm thử. Mất xác nhận một lần ghi không cho phép gửi lại thao tác đó. Trạng thái giả lập rảnh cũng không cấp phép dừng dịch vụ.

Bản `infra_r139_20261227_ouro_9328d70d73e3` gồm **420 tệp Python** dưới `chimera_tp`. Dấu vân tay cây theo ReleaseConductor là `9328d70d73e35fbb755429533fcf1eaeadddbb8f2f60f8eadca3507cdf179941`. Tệp khởi động và thư viện native được kiểm tra riêng theo từng hệ điều hành. Khi dựng từ Git, chỉ lấy các thay đổi thuộc lần phát hành này. Các bản sửa khác ở máy phát triển được giữ riêng.

## Hai vòng phản hồi

[Bài viết của Gk](https://x.com/0xGky/status/2136920657955070095) giới thiệu [Harness² của Google Research](https://github.com/google-research/harness2). Bản này vận dụng ý tưởng thử các phương án trên cùng tác vụ, rồi tham khảo kinh nghiệm khi gặp tác vụ mới. Phần được phép đổi là cách chọn đoạn mã. Trọng số, chính sách bảo vệ, quyền gọi công cụ và tập kiểm thử giữ nguyên. [Phân tích bản v1 và thử nghiệm ban đầu](CHIMERA_HARNESS_2026-12-27.md).

Với `action=agent_cycle`, `intent=refine_context`, bộ chọn tính các phương án trên cùng một đồ thị phụ thuộc. Bộ chọn bảo toàn đường đã đủ trong phương án chuẩn, ưu tiên tệp đầu và giữ các kiểm thử cần theo dõi. Khi hai đường dùng chung một tệp trung gian, xét hợp các tệp còn thiếu có thể hoàn thành cả hai trong cùng bốn chỗ. Tối đa 255 tập bổ sung với đồ thị có tối đa 24 đường. Vượt giới hạn thì dùng kết quả tốt nhất đã tìm được. Chỉ một phương án được đọc. Điểm hòa giữ phương án trước.

Ouroboros đọc ENDO cục bộ. Khi chịu tải, hệ thống chỉ thử một cách và bỏ tìm kiếm bổ sung. Thiếu tín hiệu hợp lệ thì giữ ngân sách tĩnh của yêu cầu. Khi phạm vi đầy đủ, có định danh cuộc trò chuyện, kiểm thử mới đạt ổn định và có biên nhận hợp lệ, bộ chọn được nhớ cách đã giúp tăng độ phủ. Kinh nghiệm chỉ thay đổi thứ tự thử trên đầu vào khác cùng repo, phiên và môi trường. Không ghi mã, lời nhắc hoặc lệnh vào bài học. Vòng nhớ gồm tối đa 32 ngữ cảnh trong 30 phút.

### Đo trên cây nguồn phát hành

[Số đo A/B ký Ed25519](CHIMERA_18_2_r139_context.json) gồm sáu nhóm mã. Bốn nhóm về điều phối, một nhóm về bàn giao và một nhóm về Colab. Mỗi nhóm làm nóng một cặp rồi chạy bảy cặp AB, BA luân phiên. Tổng 42 cặp, bốn đoạn mỗi nhánh. Mỗi cặp đối chiếu đồ thị, môi trường và tập kiểm thử. Điểm tính lại từ đường phụ thuộc và các tên tệp thực nhận.

* Số đường đủ đầu tệp theo nhóm tăng từ **0, 0, 0, 1, 0, 0** lên **2, 2, 2, 2, 2, 2**. Tổng 1 lên 12 tính mỗi nhóm một lần. Một đoạn có nhiều nhất 12 dòng và 420 ký tự, nên có thể chưa chứa dòng cần sửa.
* Trên 42 cặp, trung vị A/B là **1.175,57 / 1.178,32 ms**. P95 theo thứ tự tăng dần ở vị trí 40 là **1.809,01 / 1.560,63 ms**. B nhanh hơn 23 cặp. Trung vị tỷ số B/A theo từng cặp là 0,9885. Máy đang chạy thêm kiểm thử nên thời gian phản ánh điều kiện có tải. Chưa đủ căn cứ bật cho mọi tác vụ.
* Cả sáu đồ thị đều báo giới hạn quét hoặc import chưa phân tích hết. Các lượt này đều có `partial=true`, không dùng hay tạo kinh nghiệm. ENDO báo `unavailable`. Chế độ giảm tải được kiểm bằng một vòng riêng có CRC đúng và một mẫu cố tình làm sai CRC.
* Trên 63 đồ thị nhỏ, kết quả khớp phép duyệt độc lập mọi tổ hợp bốn tệp có giữ tệp đầu. Phép thử hữu hạn này không chứng minh tối ưu cho đồ thị lớn. Sửa một mẫu thời gian, sửa điểm hoặc đổi khóa xác minh đều bị từ chối.

## Giới hạn suy luận từ phép đo trên Colab

[LastKV mã cbc0bf67](https://github.com/Zefan-Cai/LastKV/tree/cbc0bf67448540050bbf48fada0d87b25bc0ad9c/llm/src/lastkv/llm) và [checkpoint 8B c3c68a80](https://huggingface.co/ZefanCai/LastKV-LLM-8B-Base/tree/c3c68a80a523a1bcb75f15582139bac9745069bd) chạy trên Tesla T4 bằng Google Colab CLI 0.8.1 ở lần thử 18.1.0. Bản 18.2.0 tạo lại gói lệnh và đối chiếu SHA-256 với lần chạy đó. Không cấp thêm máy chỉ để lặp phép đo giống hệt. Kết quả đối chiếu nằm trong [biên nhận](CHIMERA_18_2_r139_verified.json). Biên nhận gốc có thông tin tài khoản và đồng hồ riêng nên giữ cục bộ.

Mô hình được nạp mỗi lần một tầng ở FP16. Bộ câu hỏi seed 717 có 32 câu sao chép, 32 tra cứu và 32 phép cộng, mỗi đáp án một token. Chấm top-1 trên toàn bộ từ vựng. Từ lượt hai pha 20% KV ở tầng cuối của lần trước vào tầng đầu tại cùng vị trí. Điểm tại 1, 3, 5, 10 lượt lần lượt là **93, 46, 42, 39 trên 96**. NLL trung bình là 0,2571, 1,7413, 2,0482 và 2,1726. Lượt mười giảm 56,25 điểm phần trăm so với lượt đầu. Phép thử ngắn này không dự báo mọi mô hình hoặc nhiệm vụ.

Phiên 8B kéo dài 839,375 giây. Đồng hồ ghi chênh lệch 0,21 CU và không còn phiên sau khi kết thúc. Đây là quan sát, không phải hóa đơn. Các lần xin L4 và A100 hết thời gian ở bước cấp máy. Chính sách công khai luôn giới hạn một lượt kể cả khi ENDO đề xuất nhiều hơn. Sử dụng thêm GPU cần lệnh có ngân sách và phiên OAuth Colab hợp lệ. Tquota chỉ dùng để đối chiếu danh tính theo yêu cầu. [Quy định về sử dụng tài nguyên Colab](https://research.google.com/colaboratory/faq.html#disallowed-activities).

## Handoff, khôi phục và kích thước dữ liệu

[Đo trên 18 tệp thật, 21 cặp đổi thứ tự](CHIMERA_18_2_r139_shadow.json). Fleet thay 107.840 byte nội tuyến cho năm bên đọc bằng một bản dùng chung 21.568 byte và 465 byte thông báo. Thời gian trung vị A/B là 97,75 / 83,24 ms, B nhanh hơn 12/21 cặp. LastPage giảm bản sao lưu gần từ 119.885 còn 8.438 byte, cả hai cách đều cần kho nền 119.885 byte. Khôi phục đủ 18/18 tệp, trung vị tăng từ 0,1428 lên 0,3348 ms. B chậm hơn ở cả 21 cặp. Không dùng các số này để kết luận chi phí API, lưu lượng mạng hay mức giảm RAM của cả máy.

Spore thu gọn tensor trơn 16.777.216 byte xuống 5.939 byte, sai số L2 tương đối 52,69%. Với nhiễu, sai số 99,92%. Khôi phục đúng gói tin không phục hồi phần mất khi nén. Phép xoay attention cũng không bảo đảm bí mật. Các thử nghiệm âm thanh và QR trong bộ nhớ chưa đo truyền qua loa, mic và điện thoại thật.

## Đóng gói và tái lập

Windows x64, Python 3.11.7. Lệnh `uv build --wheel --offline` trả 0, có cảnh báo setuptools về kiểu bảng TOML cũ của `project.license`. Wheel `chimera_tp-18.2.0-py3-none-win_amd64.whl` dài 8.405.176 byte. SHA-256 `4bdf41dbf0fe7f820b95b10cc6b08471828c14ac2eaf845877f2fcb41ff55067`. Bốn thư viện và chương trình Windows được lấy từ bản đang phục vụ đã đối chiếu hash. Bộ kiểm tra chạy với Python cô lập, đối chiếu RECORD, 426 tệp gói đã cài, 18 mô-đun Ouroboros, chín tệp tích hợp, bảy phép thử, chữ ký Shadow và mã chạy trên Colab. Không nạp NumPy, Torch hay Transformers khi kiểm chứng.

Bản Python thuần nay cắt thanh ghi về 32 bit sau khi dịch trong bộ nén PPM, giống Rust và C. Kiểm tra cả khung tham chiếu, dữ liệu lặp, chuỗi đủ 256 giá trị và dữ liệu ngẫu nhiên. Kiểm tra đóng gói phân biệt nhập mô-đun cục bộ trong worker độc lập, thư viện tùy chọn và thư viện bắt buộc. Tệp thiếu, import bắt buộc ngoài khai báo và chữ ký sai đều làm kiểm tra thất bại.

```powershell
python -B scripts/measure_context_harness.py --verify docs/reports/CHIMERA_18_2_r139_context.json --verify-key 9a207849a596876e31b75f06a46ff3edcba548f60897ec598b875d1a2e33511a
python -m chimera_tp ouroboros verify docs/reports/CHIMERA_18_2_r139_shadow.json --verify-key b0658dc59ad4020af36f960672dcb196e9bdeb57f8b431ee8ba94df3a2451bd1
python -m pytest -q --tb=short tests/test_context_harness.py tests/test_ouroboros_numeric.py tests/test_ouroboros_platform.py tests/test_ouroboros_colab.py tests/test_ouroboros_shadow.py tests/test_immortal_relay_contract.py
```

Chữ ký dùng khóa một lần. Đối chiếu khóa công khai qua kênh tin cậy trước khi dựa vào biên nhận. Một biên nhận tự ký không chứng thực danh tính nhà phát hành.
