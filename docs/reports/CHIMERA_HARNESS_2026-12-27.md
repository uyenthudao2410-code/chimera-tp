# CHIMERA-ONE · Học cách chọn ngữ cảnh từ kết quả chạy

**Kết luận ngày 27/12/2026.** Đã áp dụng hai vòng phản hồi vào việc chọn bốn đoạn đầu tệp cho `agent_cycle`. Trên bốn nhóm đầu vào lấy từ repo, số đường phụ thuộc có đủ đoạn đầu của từng tệp tăng từ **0, 0, 0, 1** lên **2, 2, 2, 2**. Mỗi lượt vẫn đọc bốn đoạn. Cả bốn nhóm có cảnh báo về phạm vi nên đều bị loại khỏi bộ nhớ kinh nghiệm. Trạng thái **Lab, chỉ bật theo yêu cầu**.

[Học thuyết CHIMERA-ONE](../UNIFICATION_DOCTRINE.md) · [Kết quả đo từng cặp](CHIMERA_HARNESS_2026-12-27.json) · [Mã so sánh](../../scripts/measure_context_harness.py) · [Kiểm thử](../../tests/test_context_harness.py)

## Căn cứ nghiên cứu

[Bài X của Gk, ngày 26/12/2026](https://x.com/0xGky/status/2136920657955070095) giới thiệu Harness² của Google Research. Ở đây, *harness* là phần mềm bao quanh mô hình, quyết định agent thấy thông tin gì, dùng công cụ nào và kiểm tra kết quả ra sao. Nhóm tác giả giữ nguyên trọng số mô hình. Họ cho phép chỉnh lời nhắc hệ thống, quy tắc bảo vệ, bộ nhớ, hướng dẫn gọi công cụ, tác nhân phụ, kỹ năng, mã lệnh và phần bổ trợ. Kho mã hỗ trợ OpenCode và Codex, dùng Apache 2.0 cho mã của dự án và nêu rõ giới hạn hỗ trợ. Số sao trên GitHub lúc đối chiếu là khoảng **33,7 nghìn**, khác mức 335 nghìn trong bài X. Đây là số liệu thay đổi theo thời gian. [README và giấy phép Google Research, đọc ngày 27/12/2026](https://github.com/google-research/harness2)

Ở **vòng trong tác vụ**, nhóm tác giả quan sát một lượt chuẩn, lập đề xuất chung và đề xuất riêng theo miền, thử cùng đầu vào, sau đó ghép các phần được bằng chứng ủng hộ. Ở **vòng giữa các tác vụ**, họ giữ kinh nghiệm về điều kiện và kết quả. Tác vụ mới khởi đầu từ cấu hình chuẩn rồi tham khảo kinh nghiệm có liên quan. Một lần được chọn chưa chứng minh cách làm sẽ có ích ở tác vụ khác. [Xu và cộng sự, Harness² v1, ngày 09/10/2026, mục 2 và phụ lục F](https://arxiv.org/html/2610.14224v1#S2)

Điểm quan trọng với CHIMERA nằm ở thử nghiệm loại từng thành phần. Trên Gemini 3.5 Flash và OpenCode với một bước cải tiến, bỏ thư viện kinh nghiệm làm WorkBuddy-Bench giảm 3,1 điểm và JobBench giảm 1,8 điểm. Bỏ phân vai cho hai đề xuất làm giảm 2,9 và 3,7 điểm. Bỏ bước ghép làm giảm 1,6 và 1,9 điểm. Thử thêm phương án cũng tốn thêm lượt chạy. Vì vậy bản Lab giới hạn số đề xuất, dùng chung đồ thị và trả lại chỗ cho tệp ban đầu nếu đề xuất chiếm chỗ nhưng không hoàn thành thêm chuỗi nào. [Harness² v1, mục 4, bảng 3 và hình 6](https://arxiv.org/html/2610.14224v1#S4)

Các mức tăng nổi bật trong bài báo thuộc những phép đo khác nhau, trung bình trên ba lần chạy. Với OpenCode, GLM-5 tăng từ 64,2 lên 75,7 điểm WorkBuddy-Bench và từ 59,6% lên 71,4% ở **tỷ lệ tiêu chí đạt một phần của LAB**. Gemini 3.5 Flash tăng từ 31,5 lên 36,0 điểm JobBench. Không thể dùng các mức tăng này để dự báo hiệu quả của CHIMERA. [Harness² v1, bảng 1 và 2](https://arxiv.org/html/2610.14224v1#S3)

Một công trình liên quan, ACE, phân tích nguy cơ mất chi tiết khi liên tục viết lại toàn bộ ngữ cảnh. Từ đó, bản Lab chỉ thêm một bản ghi nhỏ khi có bằng chứng mới. Giới hạn thời gian, phạm vi phiên và yêu cầu biên nhận là lựa chọn riêng của CHIMERA. [Agentic Context Engineering v3, ngày 29/03/2026](https://arxiv.org/abs/2510.04618v3)

## Quyết định triển khai

[agent_cycle.py](../../chimera_tp/omega_spine/agent_cycle.py) gọi [context_harness.py](../../chimera_tp/omega_spine/context_harness.py) theo yêu cầu. Vẫn dùng công cụ MCP hiện có và bộ nhớ 32 ngữ cảnh hiện có. Không thêm dịch vụ, mô hình, trình chạy mã, kho dữ liệu riêng hoặc thư viện phụ thuộc. Không nhập mã từ Harness². Phần áp dụng giới hạn ở thứ tự lấy ngữ cảnh và cách lưu kinh nghiệm.

Ví dụ, một yêu cầu nêu bốn tệp vừa sửa. Trong số đó, `core.py` được `api.py` nhập và `test_api.py` gọi qua `api.py`. Cách chuẩn có thể dùng cả bốn chỗ cho bốn tệp vừa sửa. Cách mới có thể dành ba chỗ cho chuỗi `core.py → api.py → test_api.py` và trả chỗ cuối cho tệp thứ hai trong yêu cầu. Tệp bị dời vẫn thuộc phạm vi xác minh và có thể đọc ở lượt tiếp theo.

1. **Đối chứng.** Giữ nguyên kế hoạch kiểm thử, dấu băm, đầu tệp đã thấy và số chỗ của lượt chuẩn. Mỗi đoạn tối đa 12 dòng và 420 ký tự. Một chuỗi chỉ được tính nếu có liên kết nhập mô-đun hoặc tham chiếu dự án, đủ số bước, đủ dấu băm, đi từ tệp thay đổi đến đúng test, và mọi tệp trên đường đã có đầu tệp trong ngữ cảnh còn hiệu lực. Khớp tên hoặc đường bị cắt chưa đủ.
2. **Đề xuất và thử.** `pairs` xếp hai đầu của quan hệ mã nguồn và test. `paths` cố xếp cả các tệp trung gian. Ưu tiên test từng lỗi và nhóm cần ít chỗ trống. Chỉ tính trên đồ thị đã có, tối đa hai phương án. Nếu tất cả liên kết đều trực tiếp thì hai phương án trùng nhau và chỉ tính một lần.
3. **Ghép và kiểm lại.** Giữ tệp đầu của lượt chuẩn, các test từng lỗi và test vừa sửa đã có trong lượt chuẩn, cùng mọi chuỗi đã đủ. Muốn thay đổi phải tăng số chuỗi đầy đủ. Hòa với cách chuẩn thì giữ nguyên. Khi hai đề xuất cùng cải thiện ngang nhau, giữ đề xuất thử trước. Giữ phần giúp hoàn tất chuỗi, lấp chỗ thừa theo thứ tự ban đầu, đếm lại, rồi chỉ đọc một lô. Dữ liệu thay đổi lúc đọc vẫn đi qua kiểm tra dấu băm hiện có.
4. **Ghi nhận.** Chỉ học khi đầu vào đủ phạm vi, giao đủ các đầu tệp, môi trường ổn định, có `conversation_id` rõ ràng và lượt `verify` thực sự chạy đạt với mã 0, `cache_hit=false`, biên nhận có SHA-256, `reusable=true` và `reason=stable`. Một lượt `inspect`, lỗi, kết quả cache hay biên nhận không dùng lại được đều không tạo bài học. Bản ghi mới chỉ chứa kiểu đồ thị, tên phương án, số đo và dấu băm đầu vào cùng biên nhận.
5. **Dùng lại.** Trong cùng tiến trình, repo, phiên và môi trường, ưu tiên gợi ý gần nhất cho đầu vào khác có cùng nhóm ngôn ngữ, cùng đặc điểm trực tiếp hoặc gián tiếp và cùng trạng thái có test từng lỗi. Gợi ý chỉ sắp thứ tự thử. Vẫn phải thắng đối chứng mới. Hết 30 phút, bị đẩy khỏi 32 ngữ cảnh gần nhất hoặc khởi động lại thì gợi ý mất hiệu lực.

Nếu đồ thị bị giới hạn quét hoặc phân tích import chưa đầy đủ, chỉ `inspect` được đổi thứ tự trên các đường đã quan sát đủ, với `partial=true`. Không mượn hoặc ghi kinh nghiệm. Mất ngữ cảnh tiếp nối, đầu vào bất ổn hoặc cảnh báo ngoài danh sách cho phép đều giữ phương án chuẩn. Những điều kiện cũ của `verify`, `trial`, `peer_guard`, yêu cầu kiểm tra kiểu và nghĩa vụ xử lý test đang đỏ vẫn giữ nguyên.

## Chạy thử tại máy trạm

Từ thư mục gốc của repo, chạy một trong hai lệnh dưới đây. Lệnh đầu đo bốn nhóm có sẵn. Lệnh sau đo một nhóm tự chỉ định. Chương trình dùng một phiên MCP cục bộ tạm thời và chỉ gọi `inspect`.

```powershell
python -B scripts/measure_context_harness.py
python -B scripts/measure_context_harness.py chimera_tp/omega_spine/context_harness.py
```

Khi dùng phiên MCP chạy mã nguồn có bản bổ sung, gửi các tham số sau cho `chimera_hive_cortex`.

```json
{
  "repo": "E:\\DEV\\chimera-tp",
  "action": "agent_cycle",
  "goal": "inspect",
  "conversation_id": "context-lab",
  "changed_files": ["chimera_tp/omega_spine/context_harness.py"],
  "intent": "refine_context",
  "rounds": 2,
  "test_limit": 24
}
```

Đọc `evidence.context_harness` để xem số chuỗi chuẩn ở `baseline`, các lần thử ở `probes`, số sau ghép ở `composed`, tình trạng giao ở `delivered`, nguồn gợi ý ở `suggested_by` và việc lưu bài học ở `learned`. Giá trị `null` là chưa có phép đo. Không thấy cả trường `context_harness` thì chưa xác nhận được tính năng đã chạy. Dùng `rounds=1` để giới hạn một phương án. Bỏ `intent` để trở về hành vi cũ. Chỉ truyền `previous` khi tiếp tục cùng công việc.

## Kết quả và giới hạn

Máy Windows build 29683, Python 3.11.7, gói trong cây làm việc 18.1.0 trên nền Git `2f0386f66626` có sửa đổi chưa commit. Beacon daemon báo 18.0.0 khi bắt đầu. Các phép đo dùng mã trong cây làm việc, chưa triển khai lên daemon hay `svhome`.

**Bốn cặp trên repo.** Hai nhánh đảo thứ tự theo nhóm, mỗi nhánh vào phiên mới về mặt ngữ cảnh, không dùng `previous`. Chương trình đối chiếu dấu băm dữ liệu đồ thị liên quan, danh sách test, cảnh báo và môi trường, sau đó đếm độc lập từ các đầu tệp thực trả về. Ba nhóm bốn tệp tăng từ 0 lên 2 chuỗi mỗi nhóm. Nhóm chỉ nêu `context_harness.py` tăng từ 1 lên 2. Mỗi bên dùng đúng bốn đoạn. Cả bốn nhóm có `graph_limit`, `test_limit`, `unparsed_imports` và cùng giới hạn 24 test. Các nhóm dùng lại một số tệp nên không cộng dồn thành số lỗi hoặc số test độc lập. [Dữ liệu đo đầy đủ](CHIMERA_HARNESS_2026-12-27.json)

**Vòng học trong dự án Python tạm.** Khi chỉ thử `pairs`, lượt đầu giữ chuẩn với 0 chuỗi. Khi cho thử hai phương án, `paths` hoàn thành 1 chuỗi và pytest đạt. Sau khi đổi đầu vào, lượt mới chỉ có ngân sách một phương án đã thử `paths` trước và hoàn thành 1 chuỗi. Đổi phiên, repo hoặc môi trường, dùng lại cùng đầu vào hay làm hết hạn bài học đều ngăn việc mượn gợi ý đó. Thử với lỗi thật trong dự án tạm vẫn báo test trượt và không tạo bài học.

**Kiểm tra độc lập.** Một lượt sinh 10.000 đồ thị giả lập với seed `261014224`, 1–8 tệp sửa, 1–16 test, 0–4 tệp trung gian mỗi đường, trạng thái đã đọc và test từng lỗi ngẫu nhiên. Bộ đếm độc lập kiểm tra số chỗ, trùng tệp, giữ tệp đầu, bảo toàn chuỗi và giữ nguyên khi hòa. Có 3.483 trường hợp tăng, 6.517 giữ nguyên và 0 vi phạm. Đây là phép thử tính chất trên dữ liệu tổng hợp.

**Kiểm tra khả năng phát hiện lỗi.** Bảy thay đổi sai đưa riêng vào bộ nhớ tiến trình thử nghiệm đều gây lỗi khẳng định như dự kiến. Các lỗi gồm nhận điểm hòa, bỏ ghép, bỏ cách ly phiên, học từ cache, bỏ kiểm tra khả năng dùng lại biên nhận, bỏ kiểm tra trạng thái ổn định và chấp nhận sai độ dài đường dẫn.

**Lệnh kiểm tra** dưới đây đều kết thúc với mã 0. Có 173 test đạt, gồm 11 test mới. Một test cũ tại `tests/test_verification_obligations.py:155` cần hệ thống tệp phân biệt hoa thường nên được bỏ qua trên máy này.

```powershell
python -m compileall -q chimera_tp/omega_spine/agent_cycle.py chimera_tp/omega_spine/context_harness.py tests/test_context_harness.py scripts/measure_context_harness.py
python -m pytest -q --tb=short -ra tests/test_context_harness.py tests/test_agent_cycle.py tests/test_polyglot_cycle.py tests/test_verification_obligations.py tests/test_mcp_catalog.py tests/test_verification_inputs.py tests/test_verification_tree.py
```

**Điều còn phải đo trước khi đổi mặc định.** Dùng nhóm tác vụ sửa lỗi đại diện chưa tham gia chọn quy tắc, cùng mô hình và ngân sách. Đối chiếu ba chế độ gồm cách chuẩn, chỉ thử trong tác vụ và thử có kinh nghiệm. Đo tỷ lệ sửa đúng trên test giữ riêng, số lượt đọc tiếp, tổng token, độ trễ P95, bộ nhớ daemon và chi phí thử. Chỉ xem xét bước tiếp theo nếu chất lượng không giảm, có lợi ích đo được và có biên nhận A/B ký theo Luật 6. Bốn phép đo trên chưa đánh giá các chỉ số đó.
