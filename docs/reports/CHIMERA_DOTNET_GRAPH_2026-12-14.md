# CHIMERA-TP · Kiểm chứng build gia tăng C# trên Windows và triển khai lên svhome

Ngày 14/12/2026 · Python package 18.0.0 · [Dữ liệu đo từng lượt](./CHIMERA_DOTNET_GRAPH_2026-12-14.json) · [Mã chạy thử](../../scripts/measure_dotnet_graph.py) · [Bộ kiểm chứng báo cáo](../../scripts/verify_dotnet_report.py)

**32/32 lượt sửa C# của v47e dưới 5 giây** trên fixture gồm bốn project và hai suite xUnit. Trung vị giảm **84,69%**, từ **10,541 xuống 1,614 giây**. P95 giảm từ 12,907 xuống 1,807 giây. Lượt sửa chậm nhất mất 1,821 giây. Mỗi lượt chạy lại cả hai suite. Khi đưa lỗi trở lại, test trực tiếp vẫn đạt vì chỉ kiểm tra giá trị không âm. Test gián tiếp đi qua `Api` yêu cầu giá trị bằng 3 nên phải báo lỗi.

Mốc **5 giây** chỉ áp dụng cho lượt sửa sau lần build đầu trên workspace đã restore. Phép đo chính bắt đầu ngay trước khi ghi thay đổi và kết thúc khi MCP trả bằng chứng kiểm thử. Trong phép A/B, Python gọi trực tiếp bộ xử lý MCP trong cùng tiến trình. Phép kiểm tra qua HTTP được đo riêng trên daemon sau triển khai. Khởi động nguội của v47e có trung vị 4,952 giây, chậm nhất 6,193 giây và 5/8 lượt dưới 5 giây. Khi đổi SDK, hết thời gian giữ compiler, thiếu sản phẩm build hoặc cấu hình vượt phạm vi hỗ trợ, thời gian có thể cao hơn.

## Kết quả trước và sau

So sánh [v46j](https://github.com/uyenthudao2410-code/chimera-tp/commit/1a026332837bbbeaf030c9adaa6055fa176f279d) với [v47e](https://github.com/uyenthudao2410-code/chimera-tp/commit/9000a9df871053590f4dbb19417ffbb30a1e51d5) trên cùng máy Windows. Dùng nguyên [fixture của đợt trước](../../scripts/measure_polyglot_verification.py) và [báo cáo v46j](./CHIMERA_POLYGLOT_WORKER_2026-12-14.md) để truy nguyên cấu hình. Các số đo trước và sau dưới đây đều lấy từ đợt chạy xen kẽ mới.

- Gọi trực tiếp qua **`chimera_commit_verify`** có trung vị 10,489 → 1,624 giây, giảm 84,52%. P95 mới 1,747 giây. Chậm nhất 1,747 giây. 16/16 lượt dưới 5 giây.
- Qua **`agent_cycle`**, trung vị là 10,688 → 1,608 giây, giảm 84,96%. P95 mới 1,821 giây. Chậm nhất 1,821 giây. 16/16 lượt dưới 5 giây.
- Khi **chạy lại cùng nội dung**, trung vị là 10,634 → 1,196 giây. Lúc này số project biên dịch bằng 0 và vẫn gọi VSTest.
- Khi **khởi động nguội**, trung vị là 10,836 → 4,952 giây. Tách riêng bước tạo fixture và hai lệnh restore, trung vị 1,954 → 1,877 giây.
- Tổng thời gian **48 lần xác minh mỗi bản** là 529,27 → 102,07 giây. Số lệnh qua IronCage 192 → 96, chưa tính compiler riêng khởi tạo một lần mỗi phiên. V47e ghi nhận 64 lượt biên dịch project. V46j có 0/32 lượt sửa dưới 5 giây, chậm nhất 14,044 giây.

Mỗi đường gọi có bốn cặp A/B. Thứ tự hai bản được đảo qua các cặp. Tổng cộng 16 phiên Python mới với thư mục, runtime và tuổi thọ worker độc lập. Mỗi phiên chạy `2 → 3 → 2 → 3 → 2 → 2`. Một lần nguội, bốn lượt sửa và một lần lặp. Cùng số byte và cùng `mtime_ns` trong từng phiên. P95 lấy theo thứ hạng làm tròn lên. Mọi mẫu, kể cả lượt nguội v46j mất 12,473 giây, đều được giữ. Tải Windows có dao động. Kết quả này mô tả máy và phiên đo kể trên, chưa đủ để cam kết thời gian cho mọi repo.

Tính riêng 32 lượt sửa, tổng thời gian giảm từ 352,461 xuống 51,993 giây, tiết kiệm 300,468 giây trên chính các mẫu đã chạy. Xét riêng từng cặp, cả 8/8 trung vị đều giảm, ít nhất 8,448 và nhiều nhất 10,669 giây. Cả hai bản đều phát hiện đủ 16/16 lần đưa lỗi trở lại và xác nhận đủ 16 lần sửa đúng. Không có kết quả test nào được lấy từ cache.

Trung vị trong lượt sửa v47e là 512,1 ms cho đánh giá đồ thị và build, trong đó riêng `csc.dll` mất 144,7 ms. VSTest mất 907,7 ms. Đây là các trung vị tính độc lập. Thời gian toàn vòng còn bao gồm ghi file, chọn test, đối chiếu đầu vào, đọc TRX và đóng giao dịch.

## Vì sao v47d chưa được triển khai

V47d đạt 30/32 lượt sửa dưới 5 giây. Hai lượt `agent_cycle` vượt ngưỡng mất 7,449 và 5,895 giây. Riêng VSTest ở lượt đầu mất 4,443 giây. Lượt sau mất 1,298 giây chỉ để hỏi phiên bản SDK. Một lần chạy lại cùng nội dung mất 5,790 giây. Mục `history` giữ nguyên cả 96 mẫu A/B của đợt này. Không thể quy riêng các lượt chậm cho tải CPU hoặc cho bộ quét nền.

Mình đã thử hai chính sách lập lịch với cùng fixture, qua agent, mỗi chính sách 12 lượt sửa. Trung vị khi giữ ưu tiên Below Normal và trọng số 2 là 2,019 giây. Khi để tiến trình kế thừa ưu tiên và bỏ giới hạn trọng số, trung vị là 2,087 giây. Cả hai giữ Job Object để thu hồi tiến trình con. Chưa thấy lợi ích khi đổi chính sách nên v47e giữ nguyên ưu tiên. Trong 30,3 giây quan sát riêng, compiler giữ 12 lõi khả dụng và không bật EcoQoS.

Mã quét cũ có thể chọn cả tiến trình ngoài Chimera chỉ vì trùng tên. Bộ quét mới yêu cầu đúng tên lẫn quan hệ cha con. Windows loại tiến trình đã có Job Object và kiểm tra thời điểm khởi tạo để tránh nhầm PID. Linux chỉ xét con của các luồng thuộc daemon và kiểm tra lại PID cha. Thu hồi working set của renderer chỉ áp dụng với tiến trình con đã được chính IronCage quản lý.

## Cách giữ độ tin cậy khi giảm chi phí build

V46j gọi build toàn bộ và chạy từng project test qua `dotnet test`. Đồ thị mới phân biệt thay đổi thân hàm với thay đổi chữ ký hoặc hằng số công khai. MSBuild đánh giá project, xuất lệnh Csc và ghi băm SHA-256 cho nguồn lẫn tệp đối số. Chimera ràng buộc bằng chứng với SDK, cấu hình môi trường, tập test, dự án tham chiếu, NuGet, nguồn phát sinh và tập sản phẩm thực.

Khi chỉ một thư viện lá thay đổi nội dung, không có package hoặc project phụ thuộc trực tiếp bên dưới, lệnh đã kiểm chứng có thể được phát lại trong thư mục tạm. DLL, Portable PDB và reference assembly được kiểm tra trước khi thay các bản sao. Chimera đối chiếu CodeView, checksum PDB, tên tài liệu và SHA-256 của từng nguồn. Thay đổi reference assembly đưa giao dịch về MSBuild để biên dịch các project chịu ảnh hưởng, kể cả khi C# đã chép giá trị `const` vào assembly khác. Thay đổi ngoài tập DLL/PDB đã cho phép làm hỏng bằng chứng. Nếu ghi dở, các bản sao đã thay được khôi phục khi nội dung vẫn do Chimera ghi.

Với SDK-style tiêu chuẩn trên Windows, mỗi giao dịch dùng một khóa theo workspace. Worker Roslyn có pipe riêng, được Windows quản lý bằng Job Object, không ghim lõi hoặc bật EcoQoS cho bước xác minh .NET. Các lần chạy mới chỉ chia sẻ worker và sản phẩm build đã xác nhận. Kết quả test luôn được tạo mới. Đầu vào và đầu ra đều được đối chiếu lại khi kết thúc giao dịch.

Ở v47e, lần đầu vẫn chạy `dotnet --version`. Những lượt sau chỉ dùng lại lựa chọn SDK khi còn worker đã xác nhận, chỉ có một SDK cục bộ, không có `global.json` ở thư mục làm việc hoặc thư mục cha và băm cấu hình, compiler cùng các tệp chọn SDK vẫn khớp. Kiểm tra đường dẫn Windows dùng handle của chính tệp đang băm. Cả 32 lượt sửa chỉ cần hai lệnh con qua IronCage, `csc.dll` và `vstest.console.dll`. Số lần hỏi phiên bản trong 48 giao dịch giảm từ 48 ở v47d xuống 8 ở v47e.

VSTest chạy một lần với các DLL đã chọn. Mỗi suite cần có test thực sự chạy. Định nghĩa, DLL, mã thực thi, kết quả, bộ đếm và mã thoát phải nhất quán. Mỗi suite đã chạy phải có dòng thống kê độc lập tương ứng trong đầu ra VSTest. Đường tối ưu đặt ngôn ngữ dòng lệnh tiếng Anh cho tiến trình VSTest con. Đầu ra bị cắt hoặc định dạng chưa nhận diện sẽ khiến giao dịch không được chứng nhận.

## Kiểm tra các trường hợp có thể báo đạt sai

Bộ [thử nghiệm xUnit](../../scripts/check_dotnet_graph.py) đạt **56/56** tình huống trên đúng gói v47e. Các trường hợp cố tình gây lỗi phải trả đúng nguyên nhân và chỉ chạy test khi bằng chứng build hợp lệ.

- Lượt sửa giữ nguyên timestamp đạt sau 1,906 giây, lượt đưa lỗi trở lại bị phát hiện sau 1,849 giây. Sản phẩm sau sửa khớp từng byte với lần MSBuild biên dịch lại cả bốn project trong cùng workspace.
- Đổi hằng số công khai qua `Core → Api → Indirect.Tests` kích hoạt MSBuild và phát hiện lỗi sau 3,363 giây. Sau khi sửa, cả hai suite đạt sau 3,806 giây.
- Chép lại DLL từng đạt vào thư mục test và làm mất reference assembly lần lượt buộc build lại, sau đó phát hiện đúng lỗi sau 3,251 và 3,698 giây.
- Đưa cặp DLL/PDB cũ vào mọi đầu ra của MSBuild, sửa file đối số, đổi PDB hoặc lật một bit PDB đều bị chặn. Tập test mất một project, nguồn đổi giữa lúc biên dịch và file JavaScript đổi trong lúc kiểm thử cũng bị từ chối.
- Xóa một kết quả rồi sửa đồng bộ definition, entry và counter vẫn bị phát hiện. Cắt thêm dòng tổng kết, lặp dòng tổng kết, bỏ trống suite hoặc đánh dấu bỏ qua toàn bộ đều không được báo thành công.
- Test ngủ 20 giây với giới hạn 8 giây dừng sau 8,038 giây, mã thoát 124. Worker đóng và lượt kế tiếp build lại đủ bốn project thành công.
- Khi `global.json` xuất hiện giữa lúc test, giao dịch trả `inputs_changed`. Khi ghim SDK, cả lần đầu lẫn lần lặp đều hỏi lại CLI. Bỏ ghim buộc xác nhận lại cả bốn project.

**Kiểm tra VSTest có thực sự chạy lại khi DLL giữ nguyên.** [Phép thử bổ sung](../../scripts/check_dotnet_test_freshness.py) thêm một test xUnit đọc một byte ngoài repo rồi ghi byte đó vào nhật ký riêng. Mã nguồn, SHA-256 sản phẩm build và PID compiler đều giữ nguyên. Dữ liệu ngoài repo đổi giữa 3 và 2 với cùng kích thước và thời gian sửa. Ba lần gọi trực tiếp và ba lần qua agent tạo chuỗi `323323`. Hai lần đọc giá trị 2 đều thất bại đúng ở suite gián tiếp, dù một test khác trong cùng suite vẫn đạt. Năm lượt sau lần đầu không biên dịch project nào. Mỗi lượt đều gọi VSTest, mất từ 1,388 đến 2,104 giây. Lượt đầu mất 6,292 giây. Sáu lượt này được tách riêng khỏi A/B.

## Các vòng thử bổ sung cho coding agent

**Bản trung gian [v47b](https://github.com/uyenthudao2410-code/chimera-tp/commit/8e60b6304d830a7ce67b05e25d21aacaea34eb07)** đạt 24/24 lượt sửa dưới 5 giây, trung vị 3,053 giây. Tuy nhiên, khi chạy sau các fixture Node, ba lượt nguội / sửa / tái hiện lỗi lần lượt mất 10,281 / 5,188 / 4,015 giây qua đường trực tiếp và 6,235 / 5,094 / 5,031 giây qua agent. Một lượt chẩn đoán khác mất 6,016 giây dù chỉ biên dịch Core. Các kết quả này được lưu riêng trong `intermediate`. Đây là lý do tiếp tục tối ưu sau khi phép A/B đầu tiên đạt.

Sau nhóm Node, **v47e** chạy cùng chuỗi thao tác trong 5,328 / 2,016 / 1,781 giây trực tiếp và 5,438 / 2,000 / 1,656 giây qua agent. Windows có 54 lượt đúng kết quả mong đợi, trong đó 48 lượt JS/TS và 6 lượt C#. Trên Linux có 48 lượt JS/TS. Các nhóm gồm ESM, CommonJS, JS, TS, kiểm tra cú pháp theo lô và nội suy chuỗi.

Mình kiểm tra **chỉnh sửa liên tục** qua hai phiên độc lập, mỗi phiên 12 lượt sửa sau lần build nguội. Kết quả 24/24 dưới 5 giây. Trung vị 1,717, P95 1,956 và chậm nhất 1,969 giây. Cả hai phiên đều kết thúc bằng lượt chạy lại cùng nội dung và xác nhận compiler đã thoát sau khi đóng runtime.

Mỗi lần xác minh **C# và JavaScript cùng lúc** trên [fixture hỗn hợp](../../scripts/measure_dotnet_mixed.py) phải chạy đủ bốn suite, kể cả khi một ngôn ngữ đạt và ngôn ngữ kia lỗi. V47c dùng toàn bộ mã nguồn JS bên ngoài cây project để quyết định có giữ Roslyn hay không. Bốn lượt có đổi tệp JS mất 5,361–5,789 giây. V47e giữ tên tệp trong khóa build và vẫn so băm mọi nội dung trước và sau giao dịch. Nó chỉ tách thay đổi nội dung JS/TS ngoài tất cả thư mục project được chọn khỏi khóa C#. Tệp bổ sung do MSBuild khai báo vẫn phải khớp băm, dù nằm bên ngoài.

Đo trên hai gói, mỗi gói 12 giao dịch. Số worker giảm 5 → 1, số lượt biên dịch project giảm 26 → 12. Trung vị bốn lượt có đổi tệp JS giảm từ 5,578 xuống 1,831 giây. Các lượt này trên v47e mất 1,551–2,027 giây. Lượt chậm nhất sau lần nguội trong cả chuỗi là 2,271 giây.

[Phép thử dự phòng](../../scripts/check_dotnet_fallback.py) kiểm riêng `CHIMERA_DOTNET_INCREMENTAL=0` và repo có `Directory.Build.targets`. Cả hai đi qua build solution rồi gọi hai lệnh test riêng. Sáu lượt phải cho kết quả lỗi → đạt → lỗi, kể cả khi giữ nguyên thời gian sửa file. Tắt riêng phát lại Roslyn bằng `CHIMERA_DOTNET_REPLAY=0` vẫn giữ đồ thị MSBuild. Chỉ đặt biến cho tiến trình cần kiểm tra.

## Triển khai và chi phí bộ nhớ

[Commit runtime](https://github.com/uyenthudao2410-code/chimera-tp/commit/9000a9df871053590f4dbb19417ffbb30a1e51d5) được đóng gói từ cây riêng chỉ chứa thay đổi của đợt này. So băm 350 file Python và hook MSBuild với Git. Wheel có 351 file Python và hook khớp. Gói chung truyền 2515911 byte qua mạng, 353/353 file trích xuất khớp từng byte. Trước khi chuyển, đã kiểm tra khả năng nạp cả bản mới và bản quay lui. Cả hai máy có sáu công cụ MCP, 9923 byte JSON UTF-8 gọn và 10676 byte với bộ tuần tự mặc định.

- **Windows** chạy `infra_dotnet_graph_20261214_v47e`, PID 31784 → 23096. Tác vụ chạy đúng phiên người dùng và không có giới hạn thời gian thực thi. SHA-256 cây Python là `35723f57da7e0c9aa4fa07c1205d047216b3b6efa275ac47168651a4aa287bc6`.
- **svhome** chạy `infra_dotnet_graph_20261214_v47e_svhome`, PID 2488062 → 2595129. Dịch vụ systemd đang hoạt động, số lần khởi động lại tự động 0. SHA-256 cây Python là `57ec79e2609000ba2b9054944ddb72d38ba8755f5cbf11d4f594f08ed8e23377`.

Sau khi đổi phiên bản, daemon cần thời gian để ghi nhận lại các ứng dụng. Trên Linux, số ứng dụng được báo trực tuyến tăng từ 3/6 lên 4/6, rồi đủ 6/6 tại mẫu giây thứ 73. Trên Windows, con số này tăng từ 3/5 về mức ban đầu 4/5 tại mẫu giây thứ 58. Ứng dụng thứ năm đã ngoại tuyến từ trước. Đó là mốc quan sát qua daemon, chưa đo thời gian gián đoạn của từng ứng dụng.

Lần nhận đầu đã giải nén và so đủ 353 tệp. `peer_guard` trả mã 75 do áp lực I/O khi kiểm tra cuối. Bản cũ vẫn phục vụ. Mình giữ gói tại chỗ, chờ đủ điều kiện rồi kiểm tra lại toàn bộ nội dung và sáu công cụ trong một lượt được cấp tài nguyên mới. Gói nén tạo lại có mã băm khác nên báo cáo lưu riêng cả hai mã băm và kiểm tra từng tệp sau giải nén.

Bốn file trên svhome đã khác manifest trước đợt này. Giữ nguyên từng byte đang chạy của `apex_synergy.py`, `omega_spine/quota_shield.py`, `platform/aeon_dynamo.py` và `platform/egress_membrane.py` trong gói Linux riêng. 346/350 file Python trùng gói chung. Khi thế lại bốn băm từ Git, băm cây khớp gói chung cho cả hai phiên bản. Nội dung riêng của các tệp này không đưa lên GitHub. Epoch quay lui trên cả hai máy là `infra_polyglot_worker_20261214_v46j`. Dữ liệu JSON ghi cả băm gốc lẫn băm thực tế của Linux.

Qua **HTTP MCP trên Windows**, lượt nguội, sửa và đưa lỗi trở lại mất 5,737 / 1,925 / 1,873 giây. Agent dùng lại cùng workspace, chạy lại rồi sửa và tái hiện lỗi mất 1,362 / 1,910 / 2,120 giây. Cả 4/4 lượt sửa dưới 5 giây. Cùng một PID compiler con cho cả sáu lượt, tự thoát sau 45,0 giây không hoạt động. Bộ nhớ compiler được tính riêng. Trong A/B, trung vị RSS compiler là 134,572 MiB, lớn nhất 137,484 MiB. Ở hai phiên sửa liên tục, mẫu compiler lớn nhất là 145,191 MiB. Qua HTTP, lớn nhất 127,238 MiB.

Để đo **bộ nhớ thường trú (RSS)**, mỗi máy có 301 mẫu trước và 301 mẫu sau, cách nhau 3 giây. Trên Linux, phép đo sau triển khai chia thành hai lượt cấp tài nguyên vì mỗi tác vụ có giới hạn 900 giây. Cả hai lượt dùng chung mốc thời gian, số thứ tự mẫu liên tục và cùng PID. Mỗi mẫu gọi beacon, health, danh sách MCP và thống kê chỉ mục. Mỗi mẫu thứ năm truy vấn tìm kiếm thật. Không xóa cache hay ép thu hồi RAM khi đo.

- Trên Windows, trung vị 31,914 → 35,629 MiB, P95 41,090 → 48,332 MiB, cao nhất trong mẫu 59,480 → 53,887 MiB. Cửa sổ sau dài 900,1 giây. Bộ nhớ riêng cao nhất 61,910 MiB. Tổng RSS của tiến trình và các tiến trình con cao nhất 370,824 MiB.
- Trên svhome, trung vị 56,078 → 54,609 MiB, P95 56,875 → 55,129 MiB, cao nhất trong mẫu 58,094 → 56,355 MiB. Cửa sổ sau dài 900,0 giây. Bộ nhớ riêng cao nhất 38,613 MiB. Tổng RSS của tiến trình và các tiến trình con cao nhất 56,355 MiB. Swap tối đa 0,000 MiB.

Trung vị RSS trên Windows tăng 3,715 MiB. Tổng RSS lớn nhất của cả cây tiến trình cũng tăng từ 347,195 lên 370,824 MiB. Cửa sổ sau có lượt xác minh qua HTTP MCP và các tác vụ kiểm tra trên máy. Hai cửa sổ không có tải nền giống hệt nhau nên chưa thể quy mức chênh lệch này cho riêng thay đổi thuật toán.

Chia 301 mẫu Linux thành ba đoạn liên tiếp gồm 100, 100 và 101 mẫu, trung vị RSS lần lượt là 54,299 / 54,332 / 54,914 MiB. Mức cao nhất trong mẫu còn cách 60 MiB một khoảng 3,645 MiB. Cửa sổ 15 phút này cho thấy mức RAM khi đo, chưa xác nhận hành vi sau nhiều ngày.

P95 thời gian trả lời riêng của beacon là 33,990 → 30,958 ms trên Windows và 7,041 → 6,168 ms trên Linux. Sau triển khai, cả 61/61 truy vấn tìm kiếm trên Windows và 61/61 trên Linux có kết quả. Chỉ số bộ nhớ riêng lấy từ `private` của Windows và `RssAnon` của Linux. Tổng RSS có thể đếm lặp trang nhớ dùng chung. Hạn mức 80 MiB và mục tiêu 60 MiB trên svhome áp dụng cho RSS của daemon.

Đỉnh vòng đời tiến trình có thể xảy ra ngoài các mẫu cách nhau ba giây. V46j ghi nhận đỉnh 214,777 MiB trên Windows và 59,266 MiB trên Linux trong cửa sổ trước, sau đó Linux ghi nhận 61,102 MiB trước khi chuyển. Giá trị đỉnh vòng đời ghi nhận trên tiến trình mới là 54,160 và 57,379 MiB. Tuổi tiến trình khác nhau nên không dùng hai giá trị đỉnh này để tính phần trăm tiết kiệm.

Các tác vụ kiểm thử và triển khai trên Linux đi qua `peer_guard`. Giới hạn bộ nhớ cgroup 512 MiB, ngưỡng mềm 429.494.272 byte, swap 0, 128 tác vụ và CPU 100% của một lõi. Ở các điểm kiểm tra lưu trong JSON, RAM khả dụng thấp nhất 7887,2 MiB, load một phút cao nhất 0,529 và nhiệt độ CPU cao nhất 59,0 °C. Đã giữ nguyên cấu hình allocator và cache chỉ mục gọn.

## Phạm vi kiểm thử và tái lập

- Windows có 583 đạt, 6 bỏ qua, 100 kiểm thử con đạt. Các ca bỏ qua thuộc nhóm kiểm tra receiver và symlink phụ thuộc nền tảng, quyền tạo symlink hoặc timestamp POSIX.
- Linux có 319 đạt, 5 bỏ qua, 23 kiểm thử con đạt trên gói riêng, gồm bốn kiểm thử tích hợp ở máy chủ. Gói chung đạt riêng 315 kiểm thử. Hai lần chạy Linux đều bỏ qua 5 kiểm thử phụ thuộc Windows. Không cộng lại các nhóm trùng nhau.
- Windows dùng Python 3.11.7, Node v24.19.0, .NET SDK 10.0.102, MSBuild 18.0.7.61305, Roslyn 5.0.0-2.25612.105 và VSTest 18.0.1 x64. Fixture `net10.0` dùng Microsoft.NET.Test.Sdk 17.14.1, xUnit 2.9.3 và adapter 3.1.4. Máy Linux dùng Python 3.14.4, Node v24.22.2 và không có dotnet SDK. Các số đo biên dịch C# đều lấy từ Windows.
- Đường tối ưu cần Windows, project SDK-style tiêu chuẩn dùng cùng một framework và .NET SDK từ 9.0.200. Các phép đo thời gian dùng máy có một SDK cục bộ, không ghim phiên bản bằng `global.json`. Khi gặp cấu hình MSBuild chưa hỗ trợ, Chimera dùng đường build thông thường. Đường dự phòng vẫn dùng `dotnet test` từng project, đếm kết quả TRX và kiểm tra mã thoát. Việc đối chiếu TRX với thống kê riêng từng DLL chỉ áp dụng cho đường đồ thị. Ảnh chụp đầu vào workspace giới hạn 4.096 mục và 32 MiB, loại các thư mục sinh tự động. Các giới hạn khác gồm 24 suite, 64 project, 4.096 file sản phẩm, 256 MiB mỗi lượt băm, 16 MiB TRX và 8.192 test. Mỗi DLL và PDB đủ điều kiện phát lại có kích thước tối đa 4 MiB. Quá giới hạn phát lại sẽ để MSBuild thực hiện. Xác minh không tự chạy restore khi phát hiện tài sản NuGet không khớp.
- Nguồn định dạng đã dùng cho việc kiểm chứng gồm [Portable PDB của .NET Runtime v10.0.0](https://github.com/dotnet/runtime/blob/v10.0.0/docs/design/specs/PortablePdb-Metadata.md) và [PE/COFF cùng phiên bản](https://github.com/dotnet/runtime/blob/v10.0.0/docs/design/specs/PE-COFF.md). Việc kiểm tra lựa chọn SDK bám theo [sdk_resolver.cpp của .NET Runtime v10.0.2](https://github.com/dotnet/runtime/blob/v10.0.2/src/native/corehost/fxr/sdk_resolver.cpp) và [fx_muxer.cpp](https://github.com/dotnet/runtime/blob/v10.0.2/src/native/corehost/fxr/fx_muxer.cpp). Phạm vi là đối chiếu tính nhất quán giữa sản phẩm biên dịch, nguồn và bằng chứng kiểm thử trong workspace tin cậy.

## Đọc kết quả trong coding agent

Trên Windows, sau khi restore các project test, gọi `chimera_commit_verify` với đường dẫn tuyệt đối của repo và các tệp vừa sửa. Ví dụ sau dùng đường dẫn minh họa cho fixture. Với `agent_cycle`, xem cùng các trường trong `verify` của kết quả.

```json
{"repo":"C:/work/sample","changed_files":["Core/Calc.cs"],"offload":"local","timeout_s":90,"auto_harvest":false}
```

- `build_mode=content_graph` cho biết giao dịch đi qua đồ thị. `build.compiled_count` đếm số project đã biên dịch. Giá trị 0 vẫn cần bằng chứng chạy test mới trong `suites`. `build.replay=verified` chỉ nói về việc biên dịch, không quyết định test đạt hay lỗi.
- Khi nhận `inputs_changed` hoặc `build_busy`, chờ phần ghi kết thúc, cập nhật danh sách thay đổi rồi xác minh lại. Với `restore_required`, chạy `dotnet restore` cho project liên quan trước khi thử lại.
- Với `incomplete_selection`, xem cảnh báo và kiểm tra lại phạm vi suite. Với `unverified_build` hoặc `no_tests_run`, xem trường `stage` và chẩn đoán, chưa được coi giao dịch là đạt. Với `tests_failed`, đọc kết quả từng suite và sửa lỗi trước lần kiểm tiếp theo.

## Kiểm lại báo cáo và chạy phép đo

Từ thư mục gốc repo, có thể kiểm lại dữ liệu đã ghi mà không cần .NET SDK. Dùng Python có bật `assert`.

```powershell
python -B scripts/verify_dotnet_report.py docs/reports/CHIMERA_DOTNET_GRAPH_2026-12-14.json
python -B -m pytest -p no:cacheprovider -q tests/test_dotnet_report.py
```

Để đo lại trên Windows, dùng hai thư mục release riêng đã cài và một thư mục kết quả mới. Phép đo A/B trả mã 1 nếu có bất kỳ lượt sửa nào của bản mới mất từ 5 giây trở lên. Chỉ chạy phép đo HTTP nếu daemon đang phục vụ đúng epoch và có thể dành riêng compiler trong suốt phép đo.

```powershell
$root = Join-Path $env:LOCALAPPDATA 'chimera/releases'
$old = Join-Path $root 'infra_polyglot_worker_20261214_v46j'
$new = Join-Path $root 'infra_dotnet_graph_20261214_v47e'
$out = Join-Path $env:TEMP ("chimera-ab-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $out | Out-Null
python -B scripts/measure_dotnet_graph.py $old $new --pairs 4 --edits 4 --out "$out/ab.json"
python -B scripts/check_dotnet_graph.py $new --out "$out/controls.json"
python -B scripts/check_dotnet_test_freshness.py $new --out "$out/freshness.json"
python -B scripts/check_dotnet_fallback.py $new --out "$out/fallback.json"
python -B scripts/measure_dotnet_mixed.py $new --out "$out/mixed.json"
python -I -B scripts/measure_polyglot_verification.py $new --node-variants --node-batch --dotnet --require-proof
python -I -B scripts/measure_polyglot_verification.py $new --node-variants --node-batch --dotnet --cycle --require-proof
python -B scripts/measure_dotnet_graph.py $old $new --edits 12 --probe direct candidate
python -B scripts/measure_dotnet_graph.py $old $new --edits 12 --probe agent candidate
python -B scripts/measure_dotnet_live.py --epoch infra_dotnet_graph_20261214_v47e --out "$out/live.json"
```

SHA-256 tệp JSON đi kèm là `ac66d3bddd2b0aaff9e3072d527e7a9afad122bdc309851be515217d2fb6a0e8`. Tệp giữ timestamp nguyên ở độ phân giải nano giây. Dùng Python hoặc công cụ hỗ trợ số nguyên 64 bit để tránh làm tròn.
