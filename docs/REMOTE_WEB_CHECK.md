# Kiểm tra CHIMERA Live trên web

[Mở Live trên Windows để xem svhome](http://127.0.0.1:9780/remote?tab=live&peer=svhome&view=only) hoặc [mở trên điện thoại để xem Windows](https://svhome.example.invalid:9781/remote?tab=live&peer=win-desktop&view=only). Thay `svhome.example.invalid` trong các liên kết điện thoại bằng tên HTTPS của máy chủ trong mạng Tailscale riêng. Máy phải có quyền tới `svhome`. Địa chỉ `127.0.0.1` trên điện thoại trỏ về chính điện thoại.

Hai liên kết trên mở **Chỉ xem**. Muốn tương tác, dùng [Live có điều khiển trên Windows](http://127.0.0.1:9780/remote?tab=live&peer=svhome) hoặc [Live có điều khiển trên điện thoại](https://svhome.example.invalid:9781/remote?tab=live&peer=win-desktop), kiểm tra đúng máy đích và trạng thái nút **Chỉ xem**. Mở lại trang nếu tab còn dùng mã cũ. Khi chuyển sang chỉ xem, trình xem ngừng đồng bộ clipboard và bỏ kết quả đồng bộ còn chờ của phiên cũ. Đây là chế độ của trình xem. Quyền truy cập tới dịch vụ vẫn cần được quản lý ở máy chủ.

## Mở Windows khi màn hình đứng yên

Bản AW xử lý trường hợp bộ giải mã giữ lại ảnh khóa duy nhất. Trong [14 ca kiểm tra khởi động và phục hồi](reports/remote_web_checks_AW_20261218.json), Chromium và WebKit đã qua cả tình huống một ảnh lẫn hai ảnh bị giữ. Ca một ảnh dùng bộ giải mã mô phỏng, kiểm tra đúng màu điểm ảnh, thứ tự vẽ trước xác nhận và giữ một kết nối thêm ba giây. Đây là kiểm tra trình duyệt ở kích thước điện thoại. Cần đo riêng độ trễ cảm ứng trên điện thoại thật.

## Khi chữ vỡ hoặc có vệt màu

Bấm **Ctrl + F5** trên Windows hoặc mở lại trang từ một tab mới trên điện thoại. Để bỏ qua H.264 từ lúc mở phiên, dùng [Code 1:1 cho svhome](http://127.0.0.1:9780/remote?tab=live&peer=svhome&view=only&video=code) hoặc [Code 1:1 cho Windows](https://svhome.example.invalid:9781/remote?tab=live&peer=win-desktop&view=only&video=code). Các liên kết này giữ **Chỉ xem**. Nếu cần tương tác, bỏ `&view=only`. Bấm **Code 1:1** trong phiên để trở về tự động hoặc mở liên kết Live thông thường.

Xem [đối chiếu từng khung trên Chrome và FFmpeg](reports/remote_color_AT_20261218.json) và [ảnh đối chứng cùng kiểm tra cảm ứng](reports/remote_viewer_AT_20261218.json). Báo cáo không lưu ảnh desktop. Khi kiểm tra hình bị vỡ, ghi lại phiên bản máy phát, tên chế độ, mức băng thông, thời điểm và nội dung đang chuyển động. Số gói xác nhận đủ vẫn có thể đi kèm điểm ảnh sai.

## Dùng như ứng dụng trên điện thoại

Trên Android, mở địa chỉ HTTPS bằng Chrome. Chọn mục cài đặt ứng dụng hoặc tạo lối tắt trong trình đơn bên phải thanh địa chỉ. Tên mục có thể thay đổi theo phiên bản. Xem [hướng dẫn Chrome cho Android](https://support.google.com/chrome/answer/9658361?hl=en&co=GENIE.Platform%3DAndroid). Trên iPhone, mở bằng Safari, chọn **Chia sẻ → Thêm vào Màn hình chính** rồi bật **Mở dưới dạng ứng dụng web** khi có tùy chọn. Xem [hướng dẫn Safari của Apple](https://support.apple.com/guide/iphone/bookmark-a-website-iph42ab2f3a7/ios). Tệp khai báo ứng dụng mở đường dẫn `/remote`. Khi chạy từ biểu tượng, kiểm tra lại máy đích và tab **Live**.

Trong **Chạm + Cuộn**, vuốt một ngón để cuộn nội dung và chạm khi đang trượt để dừng. Tắt **Cuộn** khi cần kéo thả. Tách hai ngón để phóng to, giữ lại một ngón để dịch phần ảnh đã phóng. Đổi sang **Rê** khi cần căn con trỏ chính xác. Chế độ nâng cao được chọn mặc định và liên kết cũ `video=lab` vẫn hoạt động. Có thể thêm `&video=legacy` vào liên kết Live để đối chiếu trong riêng tab đang mở.

## Phạm vi của từng phiên

Bản xem trước trên loopback khóa điều khiển ở cả trang và cầu nối. Có thể dùng **Full**, thu phóng, chuyển **Code 1:1**, chỉnh chất lượng, tạm dừng và mở lại. Khi thiếu WebCodecs, trình xem dùng PNG. Cầu nối chỉ chuyển xác nhận hình, yêu cầu vẽ lại, đo kết nối và thay đổi cấu hình hình ảnh đã thương lượng. Các ứng dụng trên cùng máy có thể kết nối khi cổng đang mở.

Các cử chỉ điều khiển được thử riêng với dữ liệu tổng hợp và phiên GNOME Wayland cô lập. Chương trình kiểm thử trên màn hình làm việc chỉ xem và không lưu ảnh. Xem [cảm ứng và truyền ảnh](REMOTE_VIDEO.md) cùng [đối chứng Microsoft RDP](REMOTE_DISPLAY_COMPARISON.md). WebKit trên Windows và WebView trên Android 15 giả lập chưa đo được cảm biến, bàn phím hệ thống iOS hoặc độ trễ hiển thị trên điện thoại vật lý.

## Chạy bản xem trước AV trên Windows

[Trạng thái bản thử](http://127.0.0.1:19812/health) phải có `mode=view-only`, `peer=svhome` và `standby=infra_r123_20261218_screen_b2d9279b606f`. Nếu các trường khớp, dùng [trang thử AV](http://127.0.0.1:19812/remote?tab=live&peer=svhome&video=lab). Nếu cổng trống, chạy lệnh dưới đây từ thư mục mã nguồn AV có `benchmarks`, với bản AV đã được đặt trên `svhome`. Môi trường thử dùng Python 3.11.7, websockets 16.0 và Playwright 1.48.0.

```powershell
$epoch = 'infra_r123_20261218_screen_b2d9279b606f'
$receipt = 'ad04f6be5173ed33f51aff23da9903e869392787ea290ab26c1846b9387141a9'
python -B -u -m benchmarks.serve_remote_preview --peer svhome --port 19812 --standby $epoch --receipt $receipt
```

Tham số `--receipt` là SHA-256 của manifest **Linux** vì `svhome` phát hình. Máy phát kiểm tra tải, bộ nhớ, manifest, mã Python và thư viện native khi mở phiên. Nếu kết nối đóng với mã `1013`, so sánh các bộ đếm `deferred_*` tại `/health` trước và sau lần thử. Khi máy bận, giữ nguyên cơ chế bảo vệ và thử lại lúc tải giảm. Dùng Ctrl+C để dừng tiến trình do bạn mở sau khi kiểm tra xong.

## Kiểm tra bản xem trước AV

Đóng tab xem trước, giữ tiến trình chạy và dùng cửa sổ PowerShell thứ hai trong cùng thư mục. Chạy lần lượt khi không có phiên khác trên cùng cổng để bộ đếm xác nhận hình chỉ chứa các gói của phép thử. Thư mục kết quả phải mới. Hai lệnh WebKit cần trình duyệt tương ứng của Playwright. Nếu dùng thư mục cài riêng, đặt `PLAYWRIGHT_BROWSERS_PATH` về đúng thư mục trước khi chạy.

```powershell
$epoch = 'infra_r123_20261218_screen_b2d9279b606f'
$out = Join-Path $env:TEMP ("chimera-live-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $out
foreach ($size in '1440x900', '1366x768', '390x844', '844x390') {
    $extra = @()
    if ($size -in '390x844', '844x390') { $extra = @('--mobile') }
    python -B -m benchmarks.check_remote_web --port 19812 --viewport $size @extra --require-code-swap --require-in-place --json "$out/chrome-$size.json"
    if ($LASTEXITCODE -ne 0) { throw "Chrome $size" }
}
python -B -m benchmarks.report_remote_web "$out/chrome-1440x900.json" "$out/chrome-1366x768.json" "$out/chrome-390x844.json" "$out/chrome-844x390.json" --out "$out/chrome-summary.json"
python -B -m benchmarks.check_remote_webkit --port 19812 --epoch $epoch --viewport 390x844 --out "$out/webkit-390.json"
python -B -m benchmarks.check_remote_webkit --port 19812 --epoch $epoch --viewport 844x390 --out "$out/webkit-844.json"
python -B -m benchmarks.check_remote_safe_area --out "$out/safe-area.json"
python -B -m pytest -q -rs --tb=short tests/test_remote_video_browser.py tests/test_remote_preview.py tests/test_remote_surface_browser.py tests/test_remote_mobile_keyboard.py tests/test_remote_touch_browser.py tests/test_remote_axis_browser.py tests/test_remote_android.py tests/test_live_display.py
```

Các bài pytest chỉ dùng dữ liệu và máy nhận thử nghiệm cục bộ. Các lệnh kiểm tra web ở trên mở ảnh thật và chỉ ghi số liệu. Không lưu ảnh desktop vào báo cáo.

## Kiểm tra dịch vụ chính

Để ghi nhận kết quả cho AV, trước hết kiểm tra cả hai dịch vụ đang chạy đúng phiên bản `infra_r123_20261218_screen_b2d9279b606f`. SHA-256 của manifest Windows là `7d0eccf83e93907cfbc226041db2808594d609aaf49a6088a656ec42fa1706fc`. Đối chiếu manifest Linux với `$receipt` ở trên. Trạng thái `/health` trên cổng 19812 chỉ cho biết cấu hình bản xem trước.

Chạy các lệnh sau từ thư mục mã nguồn trên Windows có quyền truy cập mạng Tailscale riêng. Lệnh dùng hồ sơ trình duyệt tạm, đường dẫn `view=only` và lớp lọc riêng cho kết nối. Chỉ một máy đích cùng một màn hình được phép mở trong từng lượt. Bộ kiểm tra đếm gói hình, xác nhận sau vẽ, kiểm tra hàng đợi và các lệnh bị chặn. Các mốc này có thêm chi phí quan sát của Playwright.

```powershell
$remoteBase = $env:CHIMERA_REMOTE_BASE
if (!$remoteBase -or $remoteBase -notmatch '^https://[^/]+$') {
    throw "Đặt CHIMERA_REMOTE_BASE bằng địa chỉ HTTPS và cổng của máy chủ trong mạng riêng."
}
$live = Join-Path $env:TEMP ("chimera-service-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $live
python -B -m benchmarks.check_live_display --base http://127.0.0.1:9780 --peer svhome --seconds 10 --out "$live/win-to-linux.json"
if ($LASTEXITCODE -ne 0) { throw "win-to-linux" }
python -B -m benchmarks.check_live_display --base $remoteBase --peer win-desktop --mobile --seconds 10 --out "$live/mobile-to-win.json"
if ($LASTEXITCODE -ne 0) { throw "mobile-to-win" }
python -B -m benchmarks.check_live_display --base $remoteBase --peer win-desktop --mobile --engine webkit --seconds 10 --out "$live/webkit-to-win.json"
if ($LASTEXITCODE -ne 0) { throw "webkit-to-win" }
```

Mỗi lượt đạt khi lệnh trả mã `0` và tệp JSON có `ok=true`. Kiểm tra `only=true`, ít nhất một khung đã vẽ và được xác nhận, không có lỗi giải mã và hàng đợi tối đa hai khung tại thời điểm lấy mẫu. Hai lượt `--mobile` dùng khung nhìn 390×844 và cảm ứng mô phỏng trên Windows. Để đối chiếu trên thiết bị thật, mở liên kết HTTPS **Chỉ xem** ở đầu tài liệu bằng Chrome trên Android và Safari trên iPhone. Thử xoay dọc, ngang, phóng to, thu nhỏ và kiểm tra mép ảnh khi chuyển toàn màn hình.

## Kết quả ngày 18-12-2026 theo giờ Việt Nam

[Biên nhận kích hoạt AV](reports/remote_activation_both_AV_20261218.json) ghi nhận cả hai dịch vụ hoạt động, xác minh đúng 381 mô-đun Python cùng thư viện theo từng hệ điều hành. Mỗi máy vẫn giữ AU để khôi phục. [Bộ thử trình duyệt AV](reports/remote_web_checks_AV_20261218.json) qua 474/474 ca ngay lượt đầu trên Windows, gồm 47 ca cảm ứng, 212 ca hướng cuộn và quán tính, 68 ca phục hồi hình ảnh, 113 ca video và 34 ca bàn phím di động. [Thử bộ mã hóa AV](reports/remote_regression_AV_20261218.json) bao gồm Chrome, FFmpeg, so sánh ảnh và các ca lỗi khi chuyển chế độ màu.

[Biên nhận AT](reports/remote_activation_both_AT_20261218.json) xác nhận hai máy cùng dùng bản sửa bộ mã hóa. Ở chế độ tự động, [Chrome 1366×768](reports/remote_live_linux_chrome_AT_20261218.json) vẽ và xác nhận 36/36 gói. Với máy đích Windows ở 1920×1080, [Chrome di động mô phỏng](reports/remote_live_windows_chrome_mobile_AT_20261218.json) vẽ 281 khung từ 289 gói, gộp 8 gói. [WebKit di động mô phỏng](reports/remote_live_windows_webkit_mobile_AT_20261218.json) xác nhận 147 gói PNG và vẽ 146 lần. Mỗi lượt kéo dài 10 giây, một kết nối, không lỗi. Đây là lưu lượng của desktop tại thời điểm đo.

Bộ nhớ daemon được đo tách khỏi worker. Xem các lượt [Chrome máy tính](reports/remote_memory_linux_chrome_AT_20261218.json), [Chrome mô phỏng điện thoại](reports/remote_memory_windows_chrome_mobile_AT_20261218.json) và [WebKit](reports/remote_memory_windows_webkit_mobile_AT_20261218.json). Lượt Chrome di động ghi nhận thêm một worker Linux vẫn chạy khi kết thúc, nên bài kiểm tra thu hồi tiến trình trả mã 1. Worker chụp Windows đã thoát. Worker Linux còn thuộc cây dịch vụ và tiếp tục hiện diện ở đầu lượt WebKit. Có thể có phiên khác cùng lúc.

[Biên nhận AU](reports/remote_activation_both_AU_20261218.json) xác nhận phiên bản sau đó dùng cùng bộ mã hóa. AU giảm thời gian chờ tuyến trực tiếp khi có đường hầm dự phòng. Chỉ bước kết nối TCP ban đầu được giới hạn 150 ms. Nếu các tuyến còn lại không hoạt động, tuyến trực tiếp hết hạn được thử lại một lần với thời hạn 2,5 giây. Không gửi đồng thời nhiều yêu cầu mở phiên.

[Đo thời gian mở có tách từng giai đoạn](reports/remote_startup_AU_20261218.json) ghi nhận WebSocket Chrome từ 2.562 ms ở AT xuống trung vị 204,6 ms ở AU. Với WebKit, kết quả là 2.607 và 260 ms. Từ lúc tải trang đến lần quan sát thấy ảnh hoàn chỉnh đầu tiên, Chrome lần lượt mất 3.554 và 1.566 ms, WebKit mất 5.192 và 3.598 ms. Mỗi trình duyệt có một lượt trước và ba lượt sau, cùng máy đích nhưng tải thực tế thay đổi. Thời điểm xác nhận gói PNG đầu có thể sớm hơn lúc vẽ đủ cả màn hình.

[Kiểm tra màu trên dịch vụ AU](reports/remote_viewer_AU_20261218.json) giải mã riêng 8 khung AVC ở mức yêu cầu 8 Mb/s và 1 khung ở 4,2 Mb/s. Sai số trung bình so với PNG toàn khung lấy ngay sau đó lần lượt là 0,96 và 2,69 trên thang 255. Hai ảnh chụp ở thời điểm khác nhau nên sai số có thể gồm cả thay đổi thật trên desktop.

Đọc [Chrome xem Linux](reports/remote_live_linux_chrome_AU_20261218.json), [Chrome xem Windows](reports/remote_live_windows_chrome_mobile_AU_20261218.json) và [WebKit xem Windows](reports/remote_live_windows_webkit_mobile_AU_20261218.json) cùng số đo bộ nhớ [Linux](reports/remote_memory_linux_chrome_AU_20261218.json), [Windows với Chrome](reports/remote_memory_windows_chrome_mobile_AU_20261218.json) và [Windows với WebKit](reports/remote_memory_windows_webkit_mobile_AU_20261218.json). Đỉnh daemon của Windows là 50,00 MiB và của Linux là 59,63 MiB. Các tiến trình chụp chạy riêng, có lúc dùng 82,79 MiB. Không có worker mới nào còn lại cuối ba lượt đo này.

### Bản AN trên cổng kiểm thử 19807

[Chrome 159.0.8154.112](reports/remote_web_AN_20261218.json) qua 32/32 bước, gồm mở phiên, đổi giữa Code và video, thay chất lượng, kết nối lại và tiếp tục sau khi tạm ngừng. Bốn kích thước là 1440×900, 1366×768, 390×844 và 844×390. Trong 12 kết nối, trình duyệt xác nhận đủ 34/34 gói hình, tối đa 2 gói cùng chờ. Cầu nối ghi nhận 8 lần chuyển chế độ và 12 lần chỉnh chất lượng, không có gói hình chưa gửi hoặc lệnh bị chặn.

Trung vị từ thao tác đến lần đầu thấy hình là 1.979,9 ms khi mở, 182,65 ms khi chuyển sang Code và 229,1 ms khi trở về video. Khi kết nối lại, thời gian là 2.898,15 ms. Tuyến kiểm thử dùng SSH, xác minh bản dự phòng và dò thay đổi mỗi 75 ms qua Playwright. Các mốc này khác với phép đo trong [phiên GNOME riêng](REMOTE_DISPLAY_COMPARISON.md).

Với WebKit 18.0 trên Windows, cả [màn hình dọc](reports/remote_webkit_AN_390x844_20261218.json) lẫn [màn hình ngang](reports/remote_webkit_AN_844x390_20261218.json) đều hiển thị PNG 1:1. Hai lượt qua 6 kết nối, xác nhận đủ 8/8 gói hình. [Bộ thử vùng an toàn](reports/remote_safe_area_AN_20261218.json) kiểm tra các mép màn hình và vùng hiển thị thu nhỏ khi bàn phím mở. Kết quả trên mô phỏng cần được kiểm chứng tiếp với bàn phím, cử chỉ cạnh màn hình và tần số quét của điện thoại thật.

### Mốc AA

[Chrome 159.0.8154.112](reports/remote_web_AA_20261218.json) qua 32/32 bước ở 1440×900, 1366×768, 390×844 và 844×390. Có 12 kết nối, 8 lần chuyển chế độ, 12 lần chỉnh chất lượng và 86/86 khung đã gửi được xác nhận. Tối đa 2 khung chờ. Ba khung khác đã đến cầu nối khi trình xem đóng trước lúc gửi. Trung vị mở phiên trên tuyến xem thử có SSH là 1.939,5 ms. Chuyển sang Code mất 296,35 ms và trở về video mất 209,65 ms. Khi đối chiếu với bài đo GNOME, cần nhớ ở đây mỗi lần mở có thêm chi phí xác minh và khởi tạo bản thử.

WebKit 18.0 trên Windows vẽ bằng PNG. [Chiều dọc](reports/remote_webkit_AA_390x844_20261218.json) đã xác nhận 14/14 khung và còn một khung chưa gửi khi đóng. [Chiều ngang](reports/remote_webkit_AA_844x390_20261218.json) đã xác nhận 12/12 khung. Không còn gói chờ hoặc lỗi trình duyệt. [32 ca bố cục](reports/remote_safe_area_AA_20261218.json) dùng vùng tránh mép màn hình và chiều cao bàn phím mô phỏng. Kiểm tra này chưa đo Safari trên iPhone thật.

### Mốc X

[Chrome 159.0.8154.59 trên bản X](reports/remote_web_X_20261217.json) đã qua 32/32 bước ở 1440×900, 1366×768, 390×844 và 844×390. Mười hai phiên đã xác nhận đủ 36/36 gói hình, tối đa hai gói chờ cùng lúc. Cả 8 lần đổi Code và video lẫn 12 lần đổi chất lượng đều giữ kết nối. Không ghi nhận gói bị chặn, gói chưa gửi hoặc lỗi trình duyệt.

Trung vị từ khi mở đến lúc quan sát được hình đầu là 1.846,45 ms. Đổi sang Code mất 230,05 ms, về video 218,85 ms, Eco 252 ms, Auto 223,15 ms và chỉnh tay 208,75 ms. Nối lại mất 2.523,2 ms và phát tiếp 1.442,5 ms. Trang thử có chi phí mở kênh SSH, kiểm tra tải và đối chiếu bản phát. Phép đo gồm thao tác Playwright và chu kỳ quan sát 75 ms. Thời gian này và thời gian vào desktop cô lập trong bài RDP có điểm bắt đầu khác nhau.

WebKit 18.0 trên Windows đã xác nhận 7/7 gói qua 6 phiên của bản X. Cả hai hướng đều hiển thị PNG 1:1 ở 1366×768, mở toàn màn hình và xoay rồi trở lại mà giữ kết nối. Ở [390×844](reports/remote_webkit_X_390x844_20261217.json), mở, nối lại và phát tiếp lần lượt mất 2.338,4 ms, 2.594,5 ms và 1.780,1 ms. Ở [844×390](reports/remote_webkit_X_844x390_20261217.json), các số tương ứng là 2.225,9 ms, 2.615,5 ms và 1.848,5 ms. Bài web chỉ xác minh thao tác và hình ảnh trên trình duyệt Windows, chưa đo tần số quét, cảm biến và độ trễ trên điện thoại thật.

### Mốc trước bản X

[Chrome 159.0.8154.59](reports/remote_web_U_20261217.json) trên bản U đã qua 32/32 bước trên 1440×900, 1366×768, 390×844 và 844×390. Có 12 phiên, 8 lần đổi Code và video, 12 lần đổi cấu hình. Từng lần đổi này giữ kết nối. Máy gửi ghi nhận 35/35 gói hình được xác nhận, nhiều nhất hai gói đang chờ. Không có lỗi trình duyệt. Mỗi kích thước còn được thử toàn màn hình, bảng thông số, mất kết nối, nối lại, tạm dừng và phát tiếp.

Trung vị lần mở đầu là 1.818,45 ms. Đổi sang Code mất 275,1 ms, trở về video 219,65 ms, Eco 251,5 ms, Auto 221,75 ms và chỉnh tay 205,6 ms. Nối lại mất 2.519,15 ms, phát tiếp 1.471,3 ms. Phép đo quan sát ở chu kỳ 75 ms, tính cả thao tác Playwright và chi phí mở tiến trình kiểm tra trên máy phát. Đây là thời gian mở hoặc đổi cấu hình của trang thử, tách riêng với độ trễ từng thao tác.

WebKit 18.0 chạy trên Windows ở [390×844](reports/remote_webkit_U_390x844_20261217.json) và [844×390](reports/remote_webkit_U_844x390_20261217.json). Cả hai lần đều vào được PNG 1:1 ở 1366×768, mở toàn màn hình, xoay rồi quay lại hướng cũ mà giữ socket, nối lại và phát tiếp. Tổng cộng 6 phiên, 7/7 gói hình được xác nhận. Ở chiều dọc, mở mất 1.620,5 ms, nối lại 2.467,2 ms và phát tiếp 1.672,3 ms. Ở chiều ngang, các thời gian này lần lượt là 2.075,1 ms, 2.603,5 ms và 1.784,8 ms. WebKit báo giải mã ảnh cục bộ thành yêu cầu `blob:` kiểu XHR. Bộ kiểm tra đối chiếu đúng nguồn, UUID và kiểu MIME của ảnh. Không có phép đo màn hình vật lý iPhone hay Android.

Ở [bản T](reports/remote_web_T_20261217.json), Chrome đã xác nhận 36/36 gói hình. [WebKit dọc](reports/remote_webkit_T_390x844_20261217.json) và [ngang](reports/remote_webkit_T_844x390_20261217.json) đã xác nhận 8/8. Số gói trong hai đợt có thể khác nhau do chuyển động trên màn hình lúc kiểm tra.

Mốc [cổng 19780](reports/remote_web_20261217_metrics.json) là lần thử trước, khi chưa kiểm đủ 3 cấu hình chất lượng trên di động. Tên tệp báo cáo giữ ngày bắt đầu chiến dịch theo UTC.
