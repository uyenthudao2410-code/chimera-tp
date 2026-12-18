# Đối chứng CHIMERA Web và Microsoft Remote Desktop

**Trong phép thử với máy chủ GNOME, CHIMERA Web hiển thị nhiều khung hình hơn và dùng ít băng thông hơn Microsoft RDP.** Máy khách Windows dùng Chrome và trình điều khiển Microsoft ở chế độ kết xuất phần mềm, cùng qua TCP trong đường hầm SSH. Mỗi đợt tốc độ có 8 phiên hợp lệ và 192 lần gõ cho mỗi bên. Các tỷ lệ dưới đây so trực tiếp số tổng hợp của hai bên trong cùng đợt, lấy RDP làm mốc. Đây là số đo lịch sử của từng bản, chưa thể gán cho bản khác.

## So cùng sáu ảnh xoay của AV và RDP

[Phát lại trên Chrome](reports/remote_rdp_replay_AV_20261218.json) cho sai số màu thấp hơn ở 6/6 ảnh xoay đã đo trên Microsoft RDP. Sai số tuyệt đối trung vị giảm từ 0,42183 xuống 0,14666 trên thang 255, tương đương 65,23%. PSNR trung vị tăng từ 48,985 lên 55,455 dB. Sai số lớn nhất của một kênh trên sáu ảnh AV là 9/255.

Chrome 159.0.8154.112 đã vẽ và xác nhận 125/125 khung 1366×768 từ bộ mã hóa AV trong WSL ở 8 Mb/s, 30 Hz, một luồng. Từng ảnh số 11, 26, 44, 62, 79 và 95 khớp cả mã ảnh và SHA-256 của dữ liệu RGB nguồn dùng cho [lượt RDP kết xuất phần mềm](reports/remote_motion_quality_AT_20261218.json). Phép so sánh tính trên toàn bộ điểm ảnh và ba kênh. Sáu phép đo RDP được sử dụng lại. Lượt phát lại không bao gồm mạng tới máy chủ, do đó không chứng minh AV vượt RDP về FPS, độ trễ hay băng thông.

## Kiểm tra màu khi cuộn và khi đổi cảnh

[Đợt AT ngày 18-12-2026](reports/remote_motion_quality_AT_20261218.json) đo riêng độ chính xác màu trên GNOME, mỗi bên có sáu ảnh đang chuyển động cho từng cảnh. Chimera khớp từng kênh RGB ở cả 18 mẫu lia ngang, cuộn dọc và cuộn hai cột. Microsoft RDP không khớp tuyệt đối mẫu nào trong 18 mẫu đó. Ở cảnh xoay, RDP cho sai số màu tuyệt đối trung vị thấp hơn, 0,42183 so với 0,61251/255. PSNR lần lượt là 48,98 và 47,65 dB. Sau khi dừng, cả bốn ảnh cuối của AT đều khớp nguồn. Trình xem RDP dùng kết xuất phần mềm trên Windows. Hai trình xem có thể lấy mẫu ở những số khung khác nhau. Mỗi mẫu được đối chiếu với ảnh nguồn của chính khung ấy.

[Thử nghiệm AV với 796 ảnh giải mã](reports/remote_pixel_sweep_AV_20261218.json) so sánh bộ mã hóa của AV với AU trên cùng dữ liệu đầu vào, không có máy khách RDP. Khi xoay ở 30 Hz, sai số trung vị giảm 72,5% còn 0,163495/255, băng thông tăng từ 5,232 lên 8,052 Mb/s. Các chuỗi cuộn chữ và cảnh xoay 60 Hz giữ nguyên từng byte so với AU. [Thử nghiệm Chrome với 111 gói](reports/remote_chrome_colors_AV_20261218.json) còn kiểm tra đổi cấu hình ở khung thứ hai và vòng số thứ tự 65.535 về 0. Các lượt đo màu đọc điểm ảnh, vì thế không dùng để xếp hạng tốc độ.

## Kết quả đáng chú ý ngày 18-12-2026

Ở [bản AH, nguồn 30 Hz](reports/remote_display_pair_AH_20261218.json), web hiển thị **26,25 so với 13,708 khung/giây**, tăng 91,49%. Độ trễ chuyển động P95 giảm 80,13%, từ 681,62 xuống 135,43 ms. Băng thông khi chuyển động giảm 91,55%, từ 28,305 xuống 2,391 Mb/s. Thời gian trung vị đến ảnh đầu tiên giảm 72,62%, từ 1.027,76 xuống 281,45 ms.

Ở [bản AD, nguồn 60 Hz](reports/remote_display_pair_AD60_20261218.json), web hiển thị **33,417 so với 12,5 khung/giây**, tăng 167,34%. P95 chuyển động giảm 85,64%, từ 856,77 xuống 123,07 ms. Băng thông giảm 88,43%, từ 27,085 xuống 3,134 Mb/s. Nguồn yêu cầu 60 Hz nhưng phía nhận vẫn chưa đạt 60 khung/giây.

**Điểm còn thua và mức độ chắc chắn.** Cả hai đợt đều có 15/15 chỉ số tổng hợp nghiêng về web. Khi tách bốn cảnh, AD đạt 60/60 và AH đạt 59/60. Trong cảnh xoay ở AH, web dùng 3,949 giây CPU so với 3,928 giây của RDP, cao hơn 0,53%. [P95 gõ của AH](reports/remote_keyboard_AH_20261218.json) là 32,50 ms so với 40,62 ms của RDP, nhưng khoảng đo chồng nhau nên chưa phân định chắc bên nào phản hồi trước. P99 gõ nằm ngoài 15 chỉ số. Web chậm hơn ở cảnh lia ngang (45,70 so với 40,45 ms) và cuộn hai cột (52,20 so với 49,59 ms).

[Phép đo màu riêng trên AA](reports/remote_motion_quality_AA_20261218.json) cho thấy 18/18 ảnh đang cuộn hoặc lia ngang của web khớp từng byte RGB với ảnh gốc. RDP khớp 0/18. Khi xoay, cả hai còn sai số. MAE trung vị của web là 0,15787 so với 0,4224 của RDP, thấp hơn 62,63%.

Hai phép thử bổ sung sau đây đo riêng CHIMERA. Trên [máy phát Windows, bản AI](reports/remote_windows_open_AI_20261218.json), bật chế độ mở nhanh rút ngắn trung vị đến xác nhận ảnh hoàn chỉnh đầu tiên từ 811,75 xuống 586,30 ms ở 1080p (27,77%) và từ 1.368,40 xuống 961,80 ms khi thu nhỏ (29,71%). Trên [Android 15 giả lập, bản AJ](reports/remote_android_gnome_AJ_20261218.json), 32 lần chạm mất trung vị 92,9 ms và P95 127,6 ms từ khi nhấc ngón đến khi đọc được dấu hiệu phản hồi trong ảnh. GTK nhận đủ 255/255 lệnh cuộn.

WebKit trên Windows và trình giả lập Android chưa xác nhận độ mượt trên iPhone hoặc Android vật lý. Các lần thử này cũng chưa đối chứng với TeamViewer, RDP qua UDP hoặc máy chủ Windows. Xem [cách mở và kiểm tra Live](REMOTE_WEB_CHECK.md).

## Phạm vi

Máy nhận Windows chạy Chrome 159.0.8154.59 ở các mốc đầu, 159.0.8154.112 ở các loạt đối chứng từ Z và điều khiển Microsoft `AxMsRdpClient11NotSafeForScripting` trong `mstscax.dll` 10.0.29683.1000. Máy phát dùng Ubuntu, GNOME Shell/Mutter 50.1, GNOME Remote Desktop 50.2, PipeWire 1.6.2 và libx264 ABI 165. Hai bên lần lượt tạo cùng loại phiên GNOME Wayland riêng ở 1366×768, màn hình ảo 60 Hz, truyền TCP qua SSH không nén. Từng phiên chỉ nhận chuỗi phím hoặc thao tác con trỏ cố định của bài thử. Bản web đưa phím qua sự kiện bàn phím trong trình xem và đối chiếu từng lệnh trên WebSocket.

Khi màn hình vật lý máy Windows tắt, đường trình bày mặc định từng trả khung đen qua [PrintWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-printwindow). Vì vậy phép đo chọn `software`. Bộ thử đặt `RequestUseNewOutputPresenter=false` và `EnableHardwareMode=false` qua [IMsRdpExtendedSettings](https://learn.microsoft.com/en-us/windows/win32/termserv/imsrdpextendedsettings-property) để có thể đọc lại điểm ảnh. Hai cờ này mô tả yêu cầu gửi tới máy khách. Phép thử không truy vết toàn bộ bộ giải mã, không xác nhận codec RDP đã thương lượng và không đo cấu hình có tăng tốc phần cứng.

Mình dùng [MS-RDPBCGR phiên bản 63.0](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-rdpbcgr/5073f4ed-1e93-45e1-b039-6e30c385867c) và [MS-RDPEGFX phiên bản 19.0](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-rdpegfx/da5c75f9-cd99-450c-98c4-014a496942b0) làm tài liệu giao thức. Windows còn có [chính sách mã hóa phần cứng và ưu tiên AVC 4:4:4](https://learn.microsoft.com/en-us/windows/client-management/mdm/policy-csp-admx-terminalserver). Kết quả dưới đây so sánh với máy khách Microsoft nối đến máy phát GNOME. Máy phát Windows, mạng UDP và các chính sách khác cần được đo riêng.

Các bài này chưa đo TeamViewer, máy khách di động thật, mạng WAN có mất gói, nhiều màn hình, âm thanh hay thời gian từ phím vật lý đến ánh sáng phát ra từ màn hình. Trạng thái phiên bản đang phục vụ được ghi riêng trong [hướng dẫn kiểm tra Live](REMOTE_WEB_CHECK.md). Tệp SHA-256 nhận diện nội dung và không thay cho phê duyệt triển khai.

## Cách đọc kết quả

- `s` cuộn một trang chữ, `d` cuộn hai cột ngược chiều, `v` lia ngang hình có vật thể chuyển động, `f` xoay và phóng thu. 30 Hz và 60 Hz là nhịp nguồn yêu cầu. Số lần chính ứng dụng vẽ được ghi riêng ở `painted`.
- Mỗi phiên bắt đầu sau ba khoảng tải thấp liên tục. Phiên bị giới hạn một CPU, 640 MiB, ngưỡng mềm 512 MiB, 122 tác vụ, không swap. Trình giám sát kiểm tra sức khỏe máy chủ mỗi 3 giây. Chạy từng phiên riêng, đảo thứ tự hai giao thức giữa các vòng. Không loại lượt hoàn thành vì chậm.
- Hai hàng ô đen trắng đảo màu mã hóa chỉ số khung. Khi gõ, chương trình xác nhận đúng ký tự ở máy phát, kiểm tra mã ảnh trả về và chỉ tính khung đúng số. Thời gian mở tính từ kết nối tới ảnh có mã đầu tiên. P95 là phân vị thứ 95 theo thứ tự mẫu. Khoảng dưới và trên của phép đo phím có ở `typing_ranges_ms`. Nếu hai khoảng chồng nhau thì thứ tự thực vẫn chưa rõ.
- FPS đếm số mã hình khác nhau ở độ phân giải gốc trong cửa sổ chuyển động. Độ trễ chuyển động tính từ lúc phát lệnh cộng thời điểm theo lịch nguồn tới khi quan sát được mã. Chỉ số này bao gồm cả chậm vẽ ở máy phát. `last_lag_p95` phản ánh thời gian chờ ảnh cuối. Dữ liệu tính theo byte giao thức bên trong đường hầm. `effective_mbps` lấy tổng dữ liệu pha chuyển động chia cho tổng thời lượng đặt trước.
- CPU là trung vị số giây CPU của toàn phiên Linux sau khi sẵn sàng, bao gồm ứng dụng vẽ, compositor và dịch vụ truyền hình. Báo cáo cũng có CPU gồm lúc khởi động và CPU phiên chia cho số khung quan sát trong cửa sổ. RAM là đỉnh của nhóm tiến trình, tách khỏi RSS daemon. Các số này chưa bao gồm chi phí máy khách Windows.
- Đối chiếu ảnh chữ và ảnh cuối bằng SHA-256 trên byte RGB ở kích thước gốc. Với ảnh chuyển động, chạy một đợt riêng để việc đọc ảnh không làm chậm bài đo tốc độ. Dựng lại chính khung đã giải mã theo số thứ tự. MAE là sai số tuyệt đối trung bình trên kênh 8 bit. PSNR tính bằng dB, ghi `null` khi khớp tuyệt đối.
- 15 chỉ số bao gồm mở phiên và dung lượng lúc mở, gõ P50/P95 và byte mỗi phím, FPS, độ trễ chuyển động P50/P95 và ảnh cuối P95, byte chuyển động, tổng tải xuống và tải lên, MAE cuối, CPU và RAM. Chúng có tương quan. Tổng số chỉ số dẫn trước chỉ mô tả quan sát. Mỗi cặp chênh trong một chu kỳ đọc hoặc một khung được ghi chưa phân định. Đây không phải khoảng tin cậy thống kê.

## Tái hiện trong môi trường thử riêng

Dùng Python 3.11, Pillow, Playwright, Chrome, Windows SDK với aximp và csc x64. Máy Linux cần phiên người dùng có systemd, bubblewrap, GNOME Remote Desktop, GTK, Cairo và PipeWire. Cả hai máy cần dịch vụ CHIMERA hoạt động và cấu hình SSH đã xác thực tới máy thử. Đặt hai thư viện Linux trong thư mục mới trên máy nhận, sau khi biên dịch trên máy phát tương thích bằng các lệnh dưới đây. Phải giữ đúng tên tệp.

```bash
python3 scripts/build_pipewire.py --output build/video/_chimera_pipewire.so
python3 scripts/build_pipewire.py --output build/video/_chimera_x264.so
```

Mở PowerShell tại gốc mã đã cố định. Đặt `$nativeDir` thành thư mục chứa hai tệp đã kiểm tra SHA-256. Mỗi lệnh sau phải trả mã 0 trước khi tiếp tục. Dùng tên đầu ra chưa tồn tại. Nếu bị giới hạn tài nguyên, giữ nguyên thư mục và dùng lại đúng lệnh kèm `--resume` sau khi máy ổn định. Không đổi tệp hoặc gộp kết quả khi đang đo.

```powershell
$nativeDir = 'build/video'
$common = @('--native', "$nativeDir/_chimera_pipewire.so", '--codec', "$nativeDir/_chimera_x264.so",
    '--rdp-renderer', 'software', '--guest-start', 'quiet', '--web-input', 'keyboard',
    '--poll-ms', '4', '--modes', 'fvsd', '--admission-timeout', '900')
python -B -u -m benchmarks.run_display_matrix @common --rate 30 --rounds 2 --seconds 3 --keys 24 --out speed30
python -B -u -m benchmarks.run_display_matrix @common --rate 60 --rounds 2 --seconds 3 --keys 24 --out speed60
python -B -u -m benchmarks.run_display_matrix @common --rate 30 --rounds 1 --seconds 4 --keys 8 --samples 6 --out moving
python -B -m benchmarks.report_display_matrix speed30 --out speed30.json
python -B -m benchmarks.report_display_matrix speed60 --out speed60.json
python -B -m benchmarks.report_display_matrix moving --out moving.json
python -B -m benchmarks.assess_display speed30 speed60 moving --out assessment.json
```

Mỗi thư mục chứa kế hoạch, chuỗi sự kiện, phiên bản nguồn, các lượt thất bại và danh sách hoàn tất. Trình báo cáo đọc lại sự kiện, xác nhận kích thước, giới hạn, thứ tự, ảnh và điều kiện thử trước khi tính điểm. Cần phân biệt tần suất lấy mẫu của máy quan sát với nhịp tạo ảnh của nguồn.

## Các lượt kiểm chứng trước bản bàn giao

Ở [AH, 30 Hz](reports/remote_display_pair_AH_20261218.json), Chromium trên Windows dùng Chrome 159.0.8154.112. Mỗi hệ thống nhận 192 phím. Thời gian mở trung vị là 281,45 ms phía web và 1.027,76 ms phía RDP. Tốc độ quan sát là 26,25 so với 13,71 khung/giây, P95 chuyển động 135,43 so với 681,62 ms. Băng thông chuyển động là 2,391 so với 28,305 Mb/s. Một lượt RDP bị hoãn do áp lực CPU, đã được ghi trong báo cáo và chạy lại trọn phiên.

Web dẫn 15/15 chỉ số tổng hợp và 59/60 khi xét riêng từng cảnh. Cảnh xoay dùng trung vị 3,949 giây CPU phía web và 3,928 giây phía RDP. Chênh lệch đổi dấu giữa hai cặp. Cũng ở cảnh xoay, web hiển thị 98 khung riêng biệt trong hai cửa sổ đo, RDP hiển thị 65. Chia chi phí CPU toàn phiên sau khởi động cho số khung mỗi lượt, trung vị tương ứng là 80,64 và 120,85 ms CPU mỗi khung. Đây là lý do giữ mức chất lượng màu 4:4:4.

[P95 và P99 gõ của web](reports/remote_keyboard_AH_20261218.json) là 32,50 và 46,50 ms. Phía RDP là 40,62 và 49,59 ms. Hai khoảng đo đều chồng nhau, nên chỉ có thể nói web cho số quan sát thấp hơn trong lần chạy này. Mỗi cảnh có 48 phím mỗi bên, P99 của nhóm nhỏ đó trùng với phím chậm nhất.

### Kiểm tra khi mất gói và mở máy phát Windows

[Bài TCP một chặng](reports/remote_tcp_loss_wsl_AC_20261218.json) và [bài Windows qua WSL](reports/remote_tcp_win_wsl_AD_20261218.json) dùng dữ liệu thử và mất gói có kiểm soát. Một gói đo nhỏ hỗ trợ trường hợp không gộp các gói ngắn. Khi TCP gộp các lần ghi nhỏ, thử thêm gói đủ dài có thể giảm thời gian chờ truyền lại. Trình xem không gửi lại phím hoặc cú nhấp, hủy gói đo ngay khi có phản hồi và giới hạn tần suất. Các phép đo này tách khỏi so sánh desktop thật.

[Đối chứng 24 phiên Windows](reports/remote_windows_open_AI_20261218.json) dùng cùng chế độ tách tiến trình chụp ở cả hai phía. Bỏ lần khởi tạo thử bộ mã hóa giảm trung vị mở 1920×1080 từ 811,75 xuống 586,30 ms và 960×540 từ 1.368,40 xuống 961,80 ms. Trường hợp encoder không tạo được ảnh độc lập đầu tiên đã có kiểm thử chuyển sang ứng viên kế tiếp. Phép thử thay đổi cách mở bộ mã hóa trên Windows, không dùng máy khách RDP.

## Kết quả với chu kỳ đọc 4 ms

Ở [bản J, 30 Hz](reports/remote_display_pair_J_20261217.json), web dẫn 14/15 chỉ số tổng. Gõ P95 mất 61,50 ms so với 57,21 ms của RDP. Ở [60 Hz](reports/remote_display_pair_J60_20261217.json), web cũng dẫn 14/15. Đỉnh RAM phiên là 372,59 MiB so với 367,05 MiB. Đợt kiểm ảnh chuyển động của J dừng khi mới đủ 7/8 lượt hợp lệ. Lượt RDP hai cột bị chặn do tải, nên J không có kết luận đầy đủ về ảnh chuyển động.

Ở [bản L2, 30 Hz](reports/remote_display_pair_L_20261217.json), 16 lượt hợp lệ cho 26,083 FPS phía web và 14,000 FPS phía RDP. Trễ chuyển động P95 lần lượt là 140,97 và 658,29 ms. Tải chuyển động là 2,942 và 28,587 Mb/s. Ảnh chữ và ảnh cuối ở kích thước gốc khớp RGB 8/8 lượt web. Web dẫn 15/15 chỉ số tổng và 60/60 khi tách theo cảnh. Kết quả gõ vẫn cần đọc kỹ. Các khoảng P50 và P95 đều chồng nhau. P99 của 192 phím mỗi bên là 280,8 ms ở web và 57,8 ms ở RDP. Ba phím phía web vượt 100 ms, hai lần chậm chủ yếu trước ứng dụng. P99 phím nằm ngoài bộ 15 chỉ số. Các thử nghiệm Chrome độc lập cùng thời kỳ có thể ảnh hưởng đến độ trễ trên máy nhận.

## Kiểm tra bổ sung từ L2 tới U

Ở [L2, 60 Hz](reports/remote_display_pair_L60_20261217.json), web dẫn 14/15 chỉ số tổng và 57/60 chỉ số từng cảnh. Đỉnh RAM là 359,69 so với 352,41 MiB. [Bài kiểm ảnh L2](reports/remote_motion_quality_L_20261217.json) đủ tám lượt sau khi tiếp tục, có chín lần thử thất bại trong nhật ký. Cả 18 mẫu lia ngang, cuộn chữ và hai cột đều khớp từng byte RGB ở web. RDP không có mẫu nào khớp hoàn toàn. Với sáu khung xoay, MAE trung vị là 0,15410 ở web và 0,42738 ở RDP. PSNR trung vị tương ứng là 55,18 và 48,96 dB. [Đánh giá L2](reports/remote_assessment_L_20261217.json) ghi cả các cặp chưa phân định.

Các lượt sau cùng dùng nguồn 60 Hz và hai vòng đảo thứ tự. [M](reports/remote_display_pair_M60_20261217.json) đạt 15/15 tổng, 58/60 theo cảnh. CPU cảnh xoay và gõ P95 cảnh lia ngang còn chậm hơn. [P](reports/remote_display_pair_P60_20261217.json) đạt 15/15 và 59/60, còn thua CPU xoay. Web ở P đạt 33,667 FPS, tải chuyển động 3,755 Mb/s và mở 400,05 ms. RDP đạt 13,000 FPS, 27,757 Mb/s và 913,62 ms. M hoàn tất cả 16 lượt ngay lần đầu. P và L2 ở 60 Hz đều có 16 lượt hợp lệ trong 17 lần thử.

Ở [T, 60 Hz](reports/remote_display_pair_T60_20261217.json), có 16 lượt hợp lệ, một lần hoãn vì áp lực I/O. Web dẫn 15/15 chỉ số tổng và 58/60 theo cảnh. Mở 412,80 so với 901,52 ms. Gõ P95 30,70 so với 37,67 ms. Quan sát 33,542 so với 13,167 FPS. Trễ chuyển động P95 124,90 so với 616,43 ms. Tải chuyển động 3,200 so với 27,751 Mb/s. CPU toàn phiên trung vị 3,845 so với 4,060 giây, RAM tối đa 349,05 so với 352,86 MiB. Ở cảnh xoay, web tốn 4,083 so với 4,006 giây CPU, gõ P95 40,10 so với 37,12 ms. Gộp 192 phím `a` mỗi bên, gõ P99 là 53,00 so với 46,62 ms. Không có phím nào chậm hơn 100 ms. Thứ hạng P95 và P99 có thể khác nhau.

Cả [U ở 30 Hz](reports/remote_display_pair_U_20261217.json) và [U ở 60 Hz](reports/remote_display_pair_U60_20261217.json) dẫn 15/15 chỉ số tổng hợp và 59/60 theo cảnh. Mỗi bài có 16 lượt hợp lệ, riêng ở 60 Hz có thêm một lần RDP bị hoãn do tải máy. Chỉ số còn lại là thời gian CPU toàn phiên xoay hình. Web dùng 4,035 so với 4,007 giây ở 30 Hz và 4,038 so với 4,029 giây ở 60 Hz. Tại 30 Hz có 6/8 cặp dùng ít CPU hơn, tại 60 Hz là 7/8. Các chênh lệch nhỏ có thể nằm trong dao động giữa hai lượt.

- Ở 30 Hz, web và RDP lần lượt mở sau 403,70 và 921,17 ms. Gõ P95 là 30,60 và 37,25 ms, P99 là 70,00 và 42,42 ms. Tốc độ 26,333 và 14,000 FPS, trễ chuyển động P95 135,80 và 681,32 ms. Tải chuyển động 2,484 và 29,113 Mb/s. CPU trung vị 2,517 và 4,068 giây, đỉnh RAM 347,27 và 352,78 MiB. Không phím nào vượt 100 ms trong 192 phím mỗi trình xem.
- Ở 60 Hz, web và RDP lần lượt mở sau 401,60 và 915,68 ms. Gõ P95 là 28,90 và 37,37 ms, P99 là 47,40 và 50,58 ms. Tốc độ 34,042 và 13,167 FPS, trễ chuyển động P95 119,97 và 570,68 ms. Tải chuyển động 3,254 và 27,442 Mb/s. CPU trung vị 3,785 và 4,062 giây, đỉnh RAM 346,99 và 352,85 MiB. Một phím web mất 236,10 ms, gồm 234,40 ms từ gửi đến gói ảnh và 1,70 ms để quan sát mã. Chỉ có thời điểm đo tại trình xem nên chưa xác định phần chậm ở mạng hay máy gửi. RDP tối đa 56,82 ms.
- Với cả hai tần số, web có 8/8 cặp ảnh đầu và cuối khớp từng byte RGB, RDP có 0/8. Đây là hai ảnh tĩnh mỗi lượt. Phải đo riêng các ảnh trong lúc chuyển động.

### Đối chứng trên bản AA

[Đánh giá AA](reports/remote_assessment_AA_20261218.json) dùng cùng gói Linux `fc601767bd73`, PipeWire `0e2788532399`, x264 `82c76680cd8f` và Microsoft `mstscax.dll` 10.0.29683.1000. Có 16 lượt ở mỗi mức tốc độ và 8 lượt kiểm tra chất lượng riêng. Chimera dẫn 15/15 chỉ số tổng hợp chính ở mỗi mức. Khi xét từng cảnh, kết quả là 58/60 và 59/60. Khi thêm P99, cả hai mức đều còn chỉ số thua. Mọi so sánh dưới đây ghi Chimera trước rồi tới RDP.

Ở [30 Hz](reports/remote_display_pair_AA_20261218.json), thời gian mở trung vị là 428,45 và 1.020,86 ms. Gõ P50 là 23,60 và 31,38 ms, P95 là 29,70 và 40,51 ms, P99 là 240,70 và 47,92 ms. Tốc độ thực nhận là 25,79 và 13,88 FPS. Độ trễ chuyển động P95 là 143,83 và 649,89 ms, băng thông 2,341 và 28,851 Mb/s. Chimera thua P95 gõ trong cảnh cuộn dọc và dùng nhiều hơn khoảng 0,009 giây CPU toàn phiên trong cảnh xoay. Có ba lượt gián đoạn được ghi lại, trong đó có lỗi SendKeys của ActiveX. Mỗi lượt chạy lại bắt đầu bằng một phiên khách mới.

Ở [60 Hz](reports/remote_display_pair_AA60_20261218.json), mở phiên mất 430,85 và 977,58 ms. Gõ P50 là 23,10 và 31,11 ms, P95 là 30,10 và 40,40 ms, P99 là 79,20 và 56,82 ms. Tốc độ thực nhận là 34,50 và 12,96 FPS, P95 chuyển động là 123,27 và 765,29 ms, băng thông là 3,184 và 27,589 Mb/s. Với cảnh xoay, CPU là 4,089 và 4,038 giây. P99 chuyển động riêng cảnh này là 263,83 và 262,98 ms. Ở mức 30 Hz, P99 của cảnh xoay cũng cao hơn RDP, 406,77 và 231,91 ms.

[Kiểm tra hình ảnh](reports/remote_motion_quality_AA_20261218.json) cho thấy 18/18 ảnh cuộn dọc, hai cột và lia giống từng byte RGB ở Chimera, RDP đạt 0/18. Khi xoay, sai số tuyệt đối trung bình trên mỗi kênh là 0,158 và 0,422 mức màu trên thang 0–255, PSNR là 55,05 và 48,94 dB. Có 15 lần hoãn vì tải máy chủ, trong đó 14 lần do áp lực CPU.

[Chạm và cuộn](reports/remote_mobile_pointer_AA_20261218.json) có 32 lần chạm và 48 lệnh cuộn mỗi bên. Chạm P50 là 52,30 và 50,60 ms, P95 là 57,70 và 72,29 ms. Cuộn P50 là 53,50 và 206,84 ms, P95 là 74,50 và 473,75 ms. [Vuốt một ngón](reports/remote_mobile_single_wheel_AA_20261218.json) cho 36,91 và 7,81 FPS. Cả 188 lệnh của mỗi bên đều đến GTK. [Kiểm tra quãng đường](reports/remote_mobile_travel_AA_20261218.json) ghi nhận sai số tối đa 0,070 px CSS với GTK 3 và 0,027 px CSS với GTK 4 trên 16 cử chỉ. Các phép so với RDP dùng Chrome có cảm ứng trên Windows và điều khiển RDP bằng chuột. Không suy ra hiệu năng của ứng dụng Microsoft trên iOS hoặc Android.

[Hai phiên Android có ghi dấu từng khâu](reports/remote_android_stages_AA_20261218.json) dùng WebView 110 trong Android 15 giả lập, đưa 139 lệnh tới GTK. Trong một phiên AA khác không ghi dấu, sau 15 gói PNG, bộ quan sát thử nghiệm đã chặn lệnh chuyển chế độ `0x18`. Phiên đó báo hai lỗi và ảnh cuối sai, nên không được dùng để tính điểm. Đã tái hiện việc chặn trên cả Chrome và WebKit. Ở AB, bộ quan sát chỉ cho phép bản tin hai byte, giá trị 0 hoặc 1, trên đúng phiên di động đã nhận thông báo hỗ trợ trước khung đầu. Kiểm tra vẫn loại bỏ phiên có lỗi, thiếu ACK hoặc sai ảnh cuối.

### Đối chứng trên bản Z

[Báo cáo tổng hợp Z](reports/remote_assessment_Z_20261218.json) kiểm cùng mã nguồn, thư viện chụp và mã hóa, bản Microsoft và cấu hình hạn mức ở 40 lượt hợp lệ. Cả hai mức tốc độ đều dẫn ở 15 chỉ số tổng hợp và hai phân vị P99 của gõ và chuyển động. Khi tách từng cảnh, cả hai mức vẫn còn chỉ số thấp hơn RDP. Một số khoảng đo độ trễ chồng nhau. Mỗi cảnh có hai cặp ở mỗi mức tốc độ. Đây là kết quả quan sát trên cấu hình này, chưa đủ để khẳng định mọi lần gõ đều nhanh hơn.

[Ở mức 30 Hz](reports/remote_display_pair_Z_20261218.json), Chimera nhận 26,08 FPS so với RDP 13,83 FPS, băng thông 2,422 so với 29,091 Mb/s. Gõ P95 là 27,30 so với 42,34 ms và P99 là 29,70 so với 51,31 ms. Độ trễ chuyển động P95 là 139,17 so với 965,55 ms và P99 là 171,40 so với 1.184,42 ms. Khi lia ngang, FPS là 29,167 so với 29,333. Khi xoay, cả phiên dùng 4,001 giây CPU so với 3,927 giây.

[Ở mức 60 Hz](reports/remote_display_pair_Z60_20261218.json), tốc độ thực nhận là 33,58 so với 12,58 FPS và băng thông 3,148 so với 27,394 Mb/s. Gõ P95 là 32,20 so với 40,49 ms và P99 là 49,60 so với 56,72 ms. Độ trễ chuyển động P95 là 125,93 so với 847,37 ms và P99 là 155,40 so với 931,61 ms. Riêng cảnh cuộn, gõ P99 là 56,50 so với 40,72 ms. Hai lượt gõ chậm nhất trong cảnh đó đều rơi vào phím đầu. CPU khi xoay là 4,059 so với 4,056 giây, chênh lệch rất nhỏ.

[Kiểm tra trong lúc chuyển động](reports/remote_motion_quality_Z_20261218.json) dùng 6 ảnh mỗi cảnh và mỗi bên. Khi cuộn, chia hai cột và lia, 18/18 ảnh web có RGB giống hệt nguồn trong khi RDP đạt 0/18. Khi xoay, cả hai có sai khác. Sai số tuyệt đối trung vị trên mỗi kênh màu là 0,15626 so với 0,42324. PSNR trung vị là 55,07 so với 48,94 dB. Có 2, 3 và 12 lần bị hoãn lần lượt ở 30 Hz, 60 Hz và đo chất lượng. Phép đo chỉ tiếp tục sau khi máy chủ đủ tài nguyên.

### Hai bộ đệm PipeWire, lệnh cuộn và ảnh chữ

Hai loạt [8 phiên](reports/remote_pipewire_buffers_Y_20261218.json) và [16 phiên](reports/remote_pipewire_buffers_wide_Y_20261218.json) so bản Y với cùng nguồn, chỉ đổi số bộ đệm ưu tiên từ 3 xuống 2. Vùng nhớ dùng chung giảm từ 12.300 còn 8.200 KiB. Trung bình FPS mỗi phiên tăng từ 29,50 lên 31,47 và trung bình P95 chuyển động mỗi phiên giảm từ 147,06 còn 123,63 ms. CPU tăng từ 3,951 lên 3,964 giây. Riêng cảnh hai cột, tốc độ giảm từ 39,33 còn 38,67 FPS. Bộ gửi vẫn chấp nhận ba bộ đệm khi hệ thống cần.

[Bài thử dự đoán dịch chuyển](reports/remote_display_motion_Z_20261218.json) giữ nguyên số byte và vị trí điểm ảnh của 352 cặp, cùng quay về đường dự phòng ở 60 cặp khác. CPU tổng giảm 15,41%. [Ghép vùng sửa](reports/remote_display_repairs_Z_20261217.json) giảm số PNG từ 3.426 còn 489, giảm 9,43% số byte và 10,95% CPU. Khi nhánh native dừng giữa chừng, đường Python xóa byte chỉ định bộ lọc từng dòng trước khi ghi lại ảnh. Kiểm thử cố ý làm hỏng các byte này để kiểm tra đầu ra.

### Đối chứng trên bản Y

[Bản Y](reports/remote_assessment_Y_20261217.json) dùng cùng cấu hình máy nhận, mỗi tần số có 16 lượt hợp lệ. Ở [30 Hz](reports/remote_display_pair_Y_20261217.json), web dẫn 14/15 chỉ số chung và 58/60 theo cảnh. Web và RDP mở sau 400,40 và 927,36 ms, đạt 26,42 và 14,21 FPS, dùng 2,512 và 29,234 Mb/s khi chuyển động. Phím P95 là 36,6 và 36,3 ms. Hai khoảng đo giao nhau. Ở P99, RDP nhanh hơn rõ hơn với 41,61 ms so với 57,0 ms.

Ở [60 Hz](reports/remote_display_pair_Y60_20261217.json), web dẫn 15/15 chỉ số chung và 58/60 theo cảnh. Web và RDP lần lượt đạt 33,63 và 13,13 FPS, trễ chuyển động P95 là 126,10 và 582,16 ms, dùng 3,190 và 27,823 Mb/s. Gõ P95 là 29,5 và 37,20 ms. Gõ P99 là 85,7 và 43,47 ms. P99 không thuộc 15 chỉ số. Các điểm web còn thua theo cảnh gồm CPU khi xoay và gõ P95 khi cuộn chữ.

[Phép đo ảnh riêng](reports/remote_motion_quality_Y_20261217.json) hoàn tất sau hai lần tiếp tục. Tám lượt hợp lệ và 13 lượt chưa đạt điều kiện đều có trong báo cáo. Với cuộn, hai cột và lia ngang, web khớp chính xác 18/18 ảnh RGB, RDP 0/18. Trong cảnh xoay, MAE trung vị là 0,15908 và 0,42713 trên thang 8 bit. PSNR tương ứng 54,98 và 48,98 dB.

## Cảm ứng trên máy nhận Windows

Chrome nhận sự kiện chạm qua CDP tại hai kích thước 390×844 và 844×390. Ứng dụng GTK trên màn hình GNOME riêng ghi nút nhả, hướng cuộn, vị trí và mã hình. Máy khách đối chứng gửi chuột và bánh xe tới cửa sổ con của chính điều khiển RDP trong tiến trình thử. Các thao tác thử không tác động đến desktop đang sử dụng. Mỗi hướng chạy hai lần mỗi giao thức, đảo thứ tự. Phép so sánh chung bắt đầu từ lệnh tại trình xem và kết thúc ở lần quan sát mã ảnh hợp lệ trên cùng đồng hồ. Sự kiện chạm của Chrome và lệnh bánh xe Microsoft có đơn vị khác nhau. Ứng dụng thử vẽ một bước cố định cho mỗi lệnh. Không dùng bài này để suy ra quãng đường trang cuộn trong từng ứng dụng.

- [Chạm và cuộn từng bước, bản T](reports/remote_mobile_pointer_T_20261217.json) có 32 chạm và 48 bước cuộn mỗi bên. Chạm P95 57,10 so với 88,57 ms và cuộn P95 73,70 so với 417,54 ms. [Bản U](reports/remote_mobile_pointer_U_20261217.json) có tám lượt hợp lệ trong chín lần thử. Chạm trung vị 51,90 so với 51,62 ms, P95 58,80 so với 70,08 ms, P99 61,70 so với 84,50 ms. Cuộn trung vị 54,75 so với 198,67 ms, P95 76,70 so với 459,88 ms, P99 97,00 so với 518,79 ms. Toàn bài tải xuống 609.922 so với 31.537.223 byte. Trung vị CPU phiên 0,99 so với 2,11 giây, trung vị đỉnh RAM 328,84 so với 350,34 MiB.
- Khi [vuốt liên tục ở S2](reports/remote_mobile_wheel_S2_20261217.json), web và RDP lần lượt đạt 37,81 và 7,71 FPS. Ở [T](reports/remote_mobile_wheel_T_20261217.json), cả hai nhận đủ 188/188 lệnh, đạt 34,91 và 7,94 FPS. Trễ lệnh tới ảnh P95 89,50 và 704,22 ms. Ở [U](reports/remote_mobile_wheel_U_20261217.json), tám lượt đều hợp lệ, tốc độ gửi trung vị 52,27 và 52,78 Hz. Với 188 lệnh mỗi bên, web hiển thị 129 mã khác nhau, RDP hiển thị 43. Tốc độ trung vị 38,01 và 8,07 FPS, khoảng cách giữa khung P95 42,00 và 166,38 ms. Trễ lệnh tới ảnh trung vị 49,10 và 587,24 ms, P95 103,70 và 709,65 ms, P99 121,90 và 763,50 ms. Riêng pha cuộn tải xuống 581.220 và 24.841.204 byte. Trung vị CPU phiên 1,28 và 1,59 giây, trung vị đỉnh RAM 324,54 và 352,16 MiB. Ảnh cuối web khớp RGB 4/4, RDP 0/4. P95 và P99 của U cao hơn T dù nhịp khung tốt hơn.
- [Bài A/B của U](reports/remote_touch_wayland_U_20261217.json) so hai cách truyền trên cùng Chrome. Thử nghiệm bỏ duy nhất đề nghị `tiles420=1` để tạo nhánh AVC. Khôi phục tùy chọn đó giảm P95 chạm từ 117,30 xuống 57,60 ms và P95 cuộn từ 145,80 xuống 76,30 ms. Ảnh cuối chính xác 4/4 so với 0/4 ở AVC. Tám lượt hợp lệ, một lượt bị hoãn khi áp lực bộ nhớ tăng. Bài vuốt liên tục của [Q](reports/remote_mobile_swipe_Q_20261217.json) và [R](reports/remote_mobile_swipe_R_20261217.json) tách biệt với bài đối chứng Microsoft.
- [Vuốt liên tục trên hai cấu hình U](reports/remote_mobile_swipe_U_20261217.json) có 8/8 lượt hợp lệ. Cả AVC và Auto nhận 188/188 lệnh. AVC đạt 18,43 FPS và P95 220,70 ms. Auto đạt 33,75 FPS và P95 95,20 ms. Khoảng cách giữa khung P95 giảm từ 92,20 xuống 55,60 ms, số byte tải khi vuốt giảm từ 882.820 xuống 580.186. Ảnh cuối khớp RGB 4/4 ở Auto và 0/4 ở AVC.
- WebKit 18.0 trên Windows chạy bốn phiên, mỗi phiên tám chạm qua Playwright. [T](reports/remote_mobile_webkit_T_20261217.json) và [U](reports/remote_mobile_webkit_U_20261217.json) đều đủ 32/32 và 4/4 cặp ảnh đúng RGB. Tính từ nhấc tay tới mã ảnh, P50/P95/P99 lần lượt là 104/134/136 ms và 89/116/120 ms. Thời gian nhận gói đến đọc được mã P95 từ 59 xuống 30 ms. Mỗi phiên U giải nén trực tiếp 5 vùng RGB và tái dùng 11 vùng từ bộ nhớ đệm. Không suy rộng sang iPhone vật lý.

### Chạm và vuốt trên W và X

Bản X ghép chạm để chọn với vuốt một ngón để cuộn. Khi mở Lab trên trang điều khiển lần đầu, trình duyệt tự chọn **Chạm + Cuộn**. Chuỗi chạm và vuốt chạy cùng phiên. Cả hai bài đối chứng liên tục đến X dùng vuốt hai ngón ở Chrome và nấc bánh xe của điều khiển Microsoft. Số lệnh nhận được và mã hình thực sự vẽ là hai phép đếm riêng. Bài quãng đường bên dưới dùng một ngón.

[Chạm và cuộn từng bước trên X](reports/remote_mobile_pointer_X_20261217.json) có 8/8 phiên hợp lệ. Mỗi bên thực hiện 32 chạm và 48 bước cuộn. Thời gian mở phiên trung vị của Chimera và RDP lần lượt là 404,45 và 939,29 ms. Phản hồi chạm trung vị 52,60 và 52,70 ms gần như bằng nhau ở chu kỳ quan sát 4 ms. P95 là 57,10 và 84,70 ms, P99 là 61,00 và 110,00 ms. Cuộn P50/P95/P99 mất 55,00/86,10/104,50 ms so với 198,05/350,89/543,64 ms. Trung vị CPU là 1,02 và 2,19 giây, đỉnh RAM trung vị 329,26 và 349,66 MiB. Cả bốn phiên web khớp RGB ban đầu và cuối, phía RDP có 0/4 ở cả hai mốc.

[Cuộn liên tục trên X](reports/remote_mobile_wheel_X_20261217.json) cũng có 8/8 phiên hợp lệ. Cả hai phía nhận 188/188 lệnh. Tốc độ phát lệnh trung vị là 52,39 và 52,62 lệnh/s. Ứng dụng gộp nhiều thay đổi vào một lần vẽ. Trình xem quan sát được 124 và 42 mã hình chuyển động, tương ứng trung vị 34,26 và 7,88 FPS theo từng phiên. Khoảng cách khung P95 là 52,80 và 180,22 ms. Từ lúc phát lệnh tới hình đầu đã bao gồm lệnh đó, P50/P95/P99 là 63,70/96,40/126,90 ms và 594,10/690,89/722,42 ms. Tải xuống riêng lúc cuộn là 574.597 và 24.286.703 byte. Trung vị CPU phiên là 1,38 và 1,62 giây, đỉnh RAM trung vị 323,35 và 351,05 MiB.

[Chạm trên W](reports/remote_mobile_pointer_W_20261217.json) có P95 57,30 và 69,62 ms. [Vuốt liên tục trên W](reports/remote_mobile_wheel_W_20261217.json) đạt 35,09 và 7,85 FPS, P95 lệnh đến ảnh 88,70 và 692,19 ms. Chênh lệch 0,83 FPS và 7,70 ms ở phía web giữa W và X cần theo dõi, số lượt còn ít. Không dùng số thuận lợi nhất từ từng bản làm kết quả của một bản duy nhất.

[Chimera tự động và AVC trên X](reports/remote_touch_wayland_X_20261217.json) đều nhận cùng kiểu đầu vào. Chạm P95 mất 57,40 và 110,50 ms, cuộn P95 mất 93,50 và 141,20 ms. Với chế độ tự động, từ lúc trình xử lý chạm bắt đầu tới lúc gửi gói chỉ mất 0,20 ms ở trung vị. Từ gửi gói đến nhận hình là 50,65 ms, từ nhận đến quan sát được mã hình là 2,50 ms. [Vuốt liên tục](reports/remote_mobile_swipe_X_20261217.json) đạt 34,39 và 19,41 FPS. P95 từ lệnh tới ảnh là 94,40 và 242,20 ms. P95 khoảng cách khung là 56,10 và 90,40 ms. Bản tự động khớp RGB cuối 4/4.

### Android 15 và WebView 110 trên bản Z

[Bài chạm và bàn phím](reports/remote_android_contacts_Z_20261218.json) kiểm 12 thao tác đa điểm, 16 lần chạm và 16 lần vuốt. Các lần vuốt đi đúng 96 pixel CSS. Một lần chỉ trượt tiếp 20,02 pixel thay vì khoảng 53,18. Bài phát lại của AA kiểm tra riêng mẫu gộp ở cuối thao tác, lúc giữ yên và dấu thời gian khung trễ.

[Bốn phiên có GNOME](reports/remote_android_gnome_Z_20261218.json) ghi đủ 261 lệnh, 160 dấu hình, trung vị 34,75 FPS. Lệnh tới ảnh quan sát được mất 63,3 ms ở P50, 144,6 ms ở P95 và 184,9 ms ở P99. [Hai phiên chẩn đoán riêng](reports/remote_android_stages_Z_20261218.json) có 125 lệnh và 77 dấu hình. P95 khi kéo từ GTK tới chụp là 85,92 ms và từ chụp tới ghi là 9,06 ms. Các đoạn đo ở hai máy dùng đồng hồ cục bộ, không trừ trực tiếp dấu thời gian giữa hai máy. Lệnh tới ảnh gồm cả chuyển tiếp và thời gian công cụ đọc lại. Không có dữ liệu điện thoại vật lý trong các phiên này.

### Vuốt một ngón trên Y

[Bài vuốt một ngón](reports/remote_mobile_single_wheel_Y_20261217.json) có 8/8 phiên hợp lệ. Web phát thao tác chạm vào vùng điều khiển và giữ tay lúc kết thúc. Điều khiển Microsoft nhận thông điệp bánh xe. Mỗi bên nhận 188/188 lệnh, ứng dụng thử vẽ cùng một bước cho từng lệnh. Quan sát được 115 và 43 mốc ảnh, tốc độ trung vị 32,24 và 7,95 FPS. Từ lúc gửi lệnh đến ảnh, web và RDP có P95 lần lượt 100,6 và 724,29 ms, P99 là 122,7 và 779,42 ms. P95 khoảng cách hai mốc ảnh là 57,8 và 146,44 ms. Lượng tải xuống khi cuộn là 562.657 và 24.852.193 byte. Bài này đo thời gian hiển thị nội dung ứng dụng tổng hợp. Nó không đo hệ số cuộn mặc định trên điện thoại.

### Android và máy chủ GNOME trước khi sửa thao tác nhấc nhiều ngón

[Đối chứng gộp ảnh PNG](reports/remote_android_repairs_Z_pre_group_lift_20261217.json) chạy trên Android 15 giả lập, WebView 110, chuyển tiếp ADB và SSH TCP đến GTK trên GNOME cô lập 1366×768. Cả 12 phiên trong ba vòng đổi thứ tự đều khớp RGB đầu và cuối. Trình xem đọc mã khung hình mỗi 4 ms. Đồng hồ bắt đầu trong WebView, vì vậy số đo chưa tính phần cứng cảm ứng và thời gian quét màn hình. Mỗi phiên có tám lần chạm và một lần vuốt 96 pixel CSS trong khoảng 440 ms. Các cấu hình có thể phát số lệnh khác nhau do trình duyệt gộp sự kiện.

Với PNG rời rồi PNG gộp, GTK nhận 371/371 và 367/367 lệnh. Số mốc ảnh đọc được tăng từ 222 lên 232, tốc độ trung vị tăng từ 32,43 lên 35,30 FPS. Lượng tải từ lúc bắt đầu vuốt giảm từ 1.207.360 xuống 1.127.177 byte. Chi phí mỗi mốc ảnh giảm từ 5.438,6 xuống 4.858,5 byte. Trong 231 ảnh gộp có 1.614 vùng. Thời gian nhận gói đến xác nhận đã vẽ ở P95 giảm từ 19,4 xuống 12,1 ms, còn P99 tăng từ 48,3 lên 66,9 ms.

Thời gian từ lệnh cuộn đến thấy mốc ảnh ở P50 giảm từ 71,7 xuống 65,7 ms, P95 tăng từ 129,3 lên 142,1 ms, P99 giảm từ 428,7 xuống 290,8 ms. P95 khoảng cách hai khung giảm từ 64,4 xuống 55,2 ms, nhưng P99 tăng từ 88,4 lên 125,4 ms. Từ lần di chuyển đầu đến thấy phản hồi đầu tiên, P95 tăng từ 146,9 lên 306,6 ms. Mỗi nhánh chỉ có sáu lần vuốt nên phân vị này bằng lần chậm nhất. Khi chạm, P95 từ nhấc tay đến thấy ảnh là 97,5 và 96,2 ms. Báo cáo giữ mã băm của đợt thử này để phân biệt với bản sửa cử chỉ sau đó.

### Chọn cách vẽ trên Android

[Thử năm cấu hình Canvas](reports/remote_android_canvas_pilot_Z_20261218.json) trên Android 15 giả lập kết nối GNOME dùng cùng bản thử trước khi sửa vận tốc lúc nhấc ngón và thêm lịch sử cuộn. Mỗi cấu hình có hai lượt dọc và hai lượt ngang. Đã kiểm lại 20 lượt hợp lệ và giữ cả lần bị hoãn vì áp lực bộ nhớ. Mỗi lượt có tám lần chạm và một lần vuốt. Kết quả chỉ cho biết hành vi của WebView 110 trên máy giả lập này.

Giữ cấu hình gợi ý đọc lại thường xuyên, vẽ đồng bộ. Nó có thời gian mở trung vị 528,05 ms, phản hồi chạm P95 121,4 ms, 35,22 FPS và khoảng cách khung P99 64,1 ms. Để trình duyệt tự chọn đạt 37,25 FPS và khoảng cách khung P99 59,6 ms, nhưng mất 748,75 ms để mở và 178,8 ms ở P95 khi chạm. Mức P95 từ nhận gói đến xác nhận vẽ của phương án tự chọn là 2,6 ms, so với 8,7 ms của phương án giữ lại. Chỉ nhìn xác nhận vẽ sẽ bỏ qua phần chậm trước đó.

Vẽ bất đồng bộ với gợi ý đọc lại cho kết quả từ lệnh cuộn đến mốc ảnh P95 tốt nhất ở 97,9 ms, nhưng phản hồi chạm P95 lên tới 188,9 ms. Bỏ cả gợi ý đọc lại và đồng bộ chỉ đạt 29,27 FPS. Cách dùng `putImageData` cho phần ảnh gộp có chạm P95 91,7 ms, nhưng khoảng cách khung P99 lên 237,2 ms và một lượt chỉ trượt thêm 24,17 pixel CSS so với 53,17–53,18 ở các lượt khác. Đây là một trong những tình huống dùng để kiểm tra lại việc gộp mẫu khi nhấc tay.

### Quãng đường cuộn với cửa sổ GTK thật

[Báo cáo U đến X](reports/remote_mobile_travel_X_20261217.json) lưu 14 lượt hợp lệ và 2 lượt lỗi. Một lượt V bị hoãn vì áp lực I/O và một lượt GTK 4 trên V không đọc đúng sự kiện từ bộ quan sát. Vgtk sửa bộ quan sát, giữ nguyên mã truyền hình của V. Bộ kiểm độc lập đã xác nhận 16 mã băm và tính lại 56 lần kéo từ vị trí cuộn của khung có mã đã hiện trên trình duyệt.

Ở GTK 3.24.52, U đi xa gấp 6,82 lần ở trung vị. Sau bù theo kích thước trang, X có sai số tối đa 0,070 pixel CSS. Với GTK 4.22.4, Vgtk dùng pixel trực tiếp đi xa gấp 2,50 lần. Khi chọn đúng cấu hình GTK 4 trên X, sai số tối đa là 0,027 pixel CSS. Cả bốn lượt X vẽ đủ 189/189 khung. Không có cú nhấp hoặc khung cuộn sau khi giữ yên rồi nhấc tay. Thử nghiệm dùng vùng cuộn toàn màn hình, bốn khoảng di chuyển 72, −36, 48, −48 pixel CSS trên mỗi trục ở hai hướng màn hình. Mỗi lần giữ 260 ms rồi nhấc. Kết quả không đại diện cho cửa sổ nhỏ hơn, mọi toolkit hoặc quán tính của điện thoại.

### Chạy lại

Để chạy lại cần cùng cặp thư viện native, bộ mã của từng bản và một thư mục đầu ra mới. Các phép đo dưới đây chạy tuần tự. Mỗi lệnh trong ví dụ phải hoàn tất thành công trước lệnh tiếp theo.

```powershell
$touch = @('--native', "$nativeDir/_chimera_pipewire.so", '--codec', "$nativeDir/_chimera_x264.so", '--rounds', '2')
python -B -u -m benchmarks.bench_display_touch @touch --rdp --out pointer
python -B -u -m benchmarks.bench_display_touch @touch --rdp --swipe --out wheel
python -B -u -m benchmarks.bench_display_touch @touch --rdp --swipe --contacts 1 --out one-finger
python -B -u -m benchmarks.bench_display_touch @touch --out taps
python -B -u -m benchmarks.bench_display_touch @touch --swipe --out swipe
python -B -u -m benchmarks.bench_display_webkit @touch --out webkit
```

## Các mốc trước khi đổi tần suất lấy mẫu

Bản H ở nguồn 30 Hz với chu kỳ đọc danh định 12 ms đạt 25,583 FPS so với 12,542 của RDP. Hai giá trị tương ứng cho gõ P95 là 48 và 63,88 ms. Tải xuống pha chuyển động là 2,874 và 27,690 Mb/s. CPU toàn phiên trung vị là 2,384 và 3,919 giây. Điểm tổng là 15/15, từng cảnh 58/60. Riêng xoay, CPU là 4,015 so với 3,919 giây và trễ P95 là 246,27 so với 232,45 ms. Dữ liệu lưu tại `docs/reports/remote_display_pair_H_20261217.json`. Không trộn các lượt 12 ms với các lượt 4 ms.

Các bản phục vụ từ cùng mã có thể tái kiểm tra theo [hướng dẫn web](REMOTE_WEB_CHECK.md). Xem [cách bật và quay lại cấu hình trước](REMOTE_VIDEO.md) để phân biệt máy đang chạy dịch vụ gốc với tiến trình thử riêng.
