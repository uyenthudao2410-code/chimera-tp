# Truyền màn hình CHIMERA qua WebSocket

**Bản nâng cấp truyền hình và cảm ứng, ngày 18-12-2026.** Lần đầu mở Live, trình xem chọn chế độ tự điều chỉnh. Với máy tính, chế độ này ưu tiên hiển thị chữ sắc ở độ phân giải gốc, dùng H.264 khi có chuyển động lớn rồi phục hồi điểm ảnh chính xác lúc đứng yên. Trên điện thoại, trình xem điều chỉnh cả cách cuộn và thao tác khi nhấc tay.

Xem [hướng dẫn mở web chỉ xem](REMOTE_WEB_CHECK.md) và [đối chứng Microsoft RDP](REMOTE_DISPLAY_COMPARISON.md). Dữ liệu [bài đo đầu tiên](reports/remote_video_20261217_metrics.json) tách ứng dụng mô phỏng, máy Windows thật và máy chủ Linux dùng dịch vụ cũ. Mọi bài thử gửi bàn phím đến Linux đều dùng desktop GNOME riêng, ứng dụng vẽ tổng hợp và chuỗi phím cố định. Phép thử trên desktop đang dùng chỉ quan sát hình.

## Bản AW giữ kết nối khi Windows đứng hình ở khung đầu

Khi màn hình Windows đứng yên, bộ mã hóa có thể chỉ gửi một ảnh khóa H.264. Nếu trình duyệt giữ ảnh này trong bộ giải mã và máy gửi không hỗ trợ chuyển chế độ trong cùng phiên, AW hẹn kiểm tra sau 220 ms kể từ ảnh khóa đầu tiên. Khi hàng đợi đã rỗng mà chưa có ảnh hiển thị, trình xem thử giải mã phần mềm một lần với chính ảnh khóa đó và ảnh thứ hai nếu có. Nếu bộ giải mã còn bận, trình xem kiểm tra lại cách nhau 60 ms trong khoảng 600 ms đầu.

Trình xem giữ lại dấu thời gian, số thứ tự và kết nối đang mở. Việc thử lại không tự sinh xác nhận. Khi khung đã được vẽ, tab bị ẩn hoặc phiên đã thay đổi, trình xem bỏ qua lần thử. Cơ chế phục hồi cũ vẫn xử lý trường hợp bộ giải mã phần mềm cũng không xuất ảnh.

## Bản AV kiểm tra màu trước khi truyền

Ở màn hình máy tính, AV có thể dùng GBR toàn dải cho cảnh ít chi tiết từ 8 Mb/s nếu số điểm ảnh mỗi giây không vượt quá 4.800 lần tốc độ hiệu dụng tính theo kb/s. Bộ mã hóa giới hạn tốc độ hiệu dụng ở 12.000 kb/s. Trước khi gửi GBR, AV so từng kênh của mọi điểm ảnh tái tạo với ảnh BGRX đầu vào. Chỉ cần một kênh lệch hơn 12 mức trên thang 255, AV bỏ kết quả, đóng bộ mã hóa rồi phát lại chính ảnh nguồn bằng YUV 4:4:4 BT.709. Màn hình nhiều cạnh có thể vào YUV ngay. Chế độ YUV được giữ đến khi mở lại bộ mã hóa. Giới hạn 12 chỉ áp dụng cho GBR. Điện thoại tiếp tục dùng 4:2:0 hoặc các ô ảnh tương thích.

Khi chuyển màu, ảnh đầu tiên phải tự giải mã được với thông tin SPS, PPS và lát IDR đúng thứ tự. Nếu không tạo được ảnh đó, luồng thử lại cùng nguồn qua FFmpeg rồi chuyển sang truyền ô ảnh khi cần. [Năm lượt Chrome](reports/remote_chrome_colors_AV_20261218.json) nhận 111 gói, vẽ 109 ảnh và xác nhận đến cuối cả năm lượt. Hai lần đổi ngay ở ảnh thứ hai khi số thứ tự chuyển từ 65.535 về 0 đã loại ảnh chờ cũ. Không có lỗi giải mã. Tỷ lệ điểm tím trung bình của 32 khung cuộn chữ là 0,004867%, cao nhất 0,018397%.

[Đối chiếu FFmpeg trên 796 khung](reports/remote_pixel_sweep_AV_20261218.json) dùng nguồn 1366×768 và cùng thư viện x264 ABI 165. Cảnh xoay 30 Hz giảm sai số màu tuyệt đối trung vị từ 0,593896 xuống 0,163495/255, với lưu lượng tăng từ 5,232 lên 8,052 Mb/s, kể cả ảnh khóa ban đầu. Bốn chuỗi chữ và cảnh xoay 60 Hz cho kết quả giống AU từng byte. Ở chuỗi đổi cảnh hai luồng, sai số trung bình tăng từ 1,594 lên 1,647/255. Ở 1,6 Mb/s chữ đang cuộn vẫn mềm. Dùng **Code 1:1** khi cần độ chính xác từng điểm ngay trong lúc cuộn.

## Bản AT sửa vệt tím và chữ vỡ trên Linux

[Bản AT từng được kích hoạt trên cả hai máy](reports/remote_activation_both_AT_20261218.json) với mã `infra_r123_20261218_screen_74c970432627`. Mở lại tab Live để nạp trình xem mới. Khi cần bỏ qua H.264 ngay từ gói đầu tiên, [mở Code 1:1 chỉ xem](http://127.0.0.1:9780/remote?tab=live&peer=svhome&video=code&view=only). Bấm **Code 1:1** để trở lại chế độ tự động nếu trình duyệt hỗ trợ video. Tham số `video=code` chỉ áp dụng cho tab đang mở.

Với chữ dày trên nền tối, bộ mã hóa GBR trước đây có thể dành quá ít dữ liệu cho hai kênh màu. Tệp H.264 vẫn giải mã được và mọi khung đều được xác nhận, nhưng những phần vốn gần xám xuất hiện các dải tím dọc. Tăng riêng bộ đệm chỉ giúp những khung đầu. AT dùng YUV 4:4:4 BT.709 để mã hóa độ sáng riêng, giữ một mẫu màu cho mỗi điểm ảnh. Bộ đệm VBV cho máy tính tương ứng một phần ba giây ở mức trần, trước đó là một phần tư giây. Phiên di động vẫn dùng 4:2:0. Cả hai đều xuất khung ngay, không xếp thêm khung chờ.

[Đối chiếu trên Chrome và FFmpeg](reports/remote_color_AT_20261218.json) dùng cùng dữ liệu 1366×768 trên cả hai phiên bản. Với hai cột chữ cuộn ở 8 Mb/s, 30 Hz, Chrome hiển thị đủ 32/32 khung ở cả hai bản. Tỷ lệ điểm tím trung bình giảm từ 7,10428% xuống 0,00487%. Sai số tuyệt đối trung bình trên mẫu RGB giảm từ 8,43 xuống 2,96 trên thang 255. Ở 1,6 Mb/s, màu cải thiện nhưng sai số còn 9,30. Khung khóa đầu của cảnh 8 Mb/s tăng từ 128.596 lên 149.031 byte. Một số lượt băng thông thấp tốn CPU hơn. Tỷ lệ tím chỉ có ý nghĩa trên mẫu nền tối đã biết, vì nội dung thật có thể chứa màu tím.

[Kiểm tra hồi quy](reports/remote_regression_AT_20261218.json) gồm kiểm tra vùng trống ở năm độ cao và chuỗi cuộn tại ba mức băng thông. Bốn ca này đều trượt với thư viện cũ. Sau khi dừng cuộn, các thay đổi nhỏ như con trỏ nhập nhấp nháy không còn lùi mốc sửa nét 350 ms. Nếu máy gửi đang đổi chế độ, kết quả nén của chế độ cũ được bỏ trước khi cấp số thứ tự. Nhánh GStreamer dự phòng đọc vị trí bắt đầu và bước hàng từ GstVideoMeta, kể cả bước âm. Khi không có metadata, chỉ chấp nhận dữ liệu vừa đúng kích thước BGRx đóng gói.

## Khởi động video di động từ bản AS

Mã phiên bản là `infra_r123_20261218_screen_90582db8f5dd`. [Kết quả hồi quy AS](reports/remote_regression_AS_20261218.json) ghi lại 49 ca chọn lọc, gồm các tình huống trình duyệt giữ hai hình đầu tiên, chuyển chế độ trong phiên, thay bộ giải mã và thu phóng. Các nhóm kiểm tra Python có một số ca trùng nhau nên cần đọc riêng từng nhóm.

Với luồng H.264 4:2:0 trên điện thoại, một số bộ giải mã nhận cả khung khóa và khung kế tiếp rồi giữ chúng trong bộ đệm. Máy gửi chờ xác nhận nên không thể gửi khung thứ ba. Nếu máy gửi chưa xác nhận khả năng chuyển sang PNG trên cùng kết nối, trình xem thử lại đúng hai khung này sau 220 ms khi hàng đợi giải mã đã trống và chưa có hình. Lần thử lại dùng gợi ý `prefer-software`, giữ nguyên thời điểm trình chiếu và số thứ tự, không xác nhận sớm. Chỉ hai khung đầu có kích thước tối đa 2 MiB mỗi khung mới được giữ để thử lại. Nếu hình đã xuất hiện, phiên đã đóng hoặc chuyển chế độ, lần thử bị hủy.

Khi ảnh vừa khung trên điện thoại và mỗi chiều của hình gốc có ít nhất 1,25 lần số điểm ảnh vật lý đang hiển thị, trình xem không yêu cầu thêm một bản toàn màn hình qua HTTP ở mức 1×. Khi phóng to, cơ chế lấy ảnh chi tiết theo vùng vẫn hoạt động.

## Kiểm tra cảm ứng trên AR

[79 ca trình duyệt chọn lọc trên AR](reports/remote_regression_AR_20261218.json) gồm 75 ca đạt ngay và bốn ca chỉ đạt khi chạy lại riêng. Cả bốn đều đạt hai lần liên tiếp khi chạy lại. [32 bố cục trên AR](reports/remote_safe_area_AR_20261218.json) đã qua kiểm tra vùng an toàn.

Mã phiên bản kiểm tra là `infra_r123_20261218_screen_b00eed6f9d0f`. Bộ phát hình và mã xử lý cử chỉ thuộc gói Python 18.0.0. Trình xem nội suy phóng ảnh theo thời gian thực trong 240 ms. Nếu trình duyệt bỏ lỡ một số khung, lần vẽ sau tính lại vị trí ở thời điểm hiện tại. Khi người dùng bật giảm chuyển động, ảnh đến ngay mức phóng đích ở lần vẽ đầu tiên. Đóng bàn phím hoặc xoay màn hình trong chế độ toàn màn hình sẽ hiện lại thanh công cụ trong 2,4 giây.

Bản AR sửa riêng lớp ảnh khi trình duyệt giảm chuyển động. Trên AQ, CSS vẫn tạo một chuyển tiếp rất ngắn dù đồng hồ thu phóng đã tới đích. Ở khung đầu, lớp ảnh còn ở 1× trong khi tọa độ chạm đã tính theo 2,4×. Trên AR, Chromium và WebKit đều đọc được 2,4× từ lớp ảnh tại ba mốc 16, 120 và 260 ms. Không có lệnh chuột gửi ra máy đích. Khi dùng chuyển động bình thường, nội suy 240 ms vẫn hoạt động.

[Thử chạm kép trên AQ](reports/remote_touch_interval_AQ_20261218.json) cho kết quả 2,4× cả bốn lượt Chromium và WebKit. Trình xem không gửi cú nhấp nào, kể cả khi ngón cuối nhấc sau mốc 300 ms. Trong [phép phát lại sáu chuỗi Android](reports/remote_android_dispatch_AQ_20261218.json), hai cú vuốt số 42 và 57 từng mất đà còn 0,01 pixel CSS. AQ giữ 51,11 và 53,18 pixel trên Chromium, 47,84 và 53,32 pixel trên WebKit. Hai trường hợp giữ tay lâu số 9 và 56 đều dừng, sai số do làm tròn dưới 0,01 pixel. Ở số 19 và 48, quãng đà vẫn ngắn hơn khi phát riêng điểm cuối di chuyển. Trình xem ưu tiên hãm khi không đủ dữ kiện.

[Android 15 trước lần chỉnh phóng ảnh cuối, bản AP](reports/remote_android_contacts_AP_20261218.json) ghi nhận 16/16 cú vuốt đúng hướng, sai số quãng đường trong thời gian tiếp xúc bằng 0 pixel CSS. 12 bài nhiều ngón, thu phóng, kéo và hủy đều qua. Khi nhấc tay sau cú chạm, trung vị và P95 tới khi xác nhận ảnh là 8,4 và 34,5 ms ở chiều dọc, 6,05 và 18,6 ms ở chiều ngang. Đây là phản hồi ảnh tổng hợp cục bộ trong WebView 110.0.5481.154, không tính đường truyền tới máy đích. Ba cú vuốt có đà ngắn hơn do dấu thời gian nhấc. Hai lượt đầu chưa thấy WebView đổi chiều cao khi bật bộ gõ ở mốc kiểm tra 750 ms. Lượt chạy lại đã qua cả hai chiều với cùng giới hạn. Lượt nhiều ngón đầu gặp lỗi khi đổi chiều và được đo lại. Các kết quả đối chứng GNOME, Microsoft RDP và Android qua mạng trong [báo cáo so sánh](REMOTE_DISPLAY_COMPARISON.md) có mã bản đo riêng.

## Mở Live và đổi cấu hình

Mở `/remote?tab=live&peer=svhome` ở máy nhận Windows. Trên điện thoại dùng địa chỉ HTTPS của máy phục vụ, chọn máy đích rồi mở **Live**. Thêm `&view=only` khi chỉ muốn quan sát. Trên trình duyệt có WebCodecs, máy tính đề nghị H.264 4:4:4 khi hỗ trợ. Với `desktop=1`, một khung tĩnh có thể bắt đầu trực tiếp bằng PNG gốc. Chế độ tiết kiệm dùng 4:2:0. Chọn **Code 1:1** để đọc ở độ phân giải gốc. Bảng chẩn đoán tách RTT mạng khỏi P95 nhận → vẽ và cho biết kích thước, tốc độ dữ liệu, số khung bỏ qua và lỗi. Các số này không đo thời gian quét màn hình.

Thêm `&video=legacy` để dùng cách chọn đường truyền và cảm ứng cũ cho tab hiện tại. Xóa tham số này để bật lại chế độ nâng cao. Liên kết cũ có `video=lab` và `video=adaptive` tiếp tục hoạt động. Các tính năng đòi hỏi hai đầu cùng hỗ trợ chỉ được dùng sau khi thương lượng.

Trên Windows, máy gửi tách DXGI, GDI và NVENC ra tiến trình con theo phiên. Chỉ cấu hình máy chủ `CHIMERA_WS_CAPTURE_WORKER=0` mới chọn lại đường chụp trực tiếp. Tiến trình con cần thêm thời gian khởi động. Khi đọc số liệu, tính riêng bộ nhớ daemon và cả nhóm tiến trình chụp.

Khi mở phiên Windows, trình chụp khởi tạo bộ mã hóa trực tiếp trên màn hình được chọn. Khi cần FFmpeg và phát hiện trình điều khiển NVIDIA, máy gửi thử mã hóa kích thước thật trước. Nếu bộ mã hóa không tạo được khung độc lập đầu tiên, máy gửi chuyển sang ứng viên kế tiếp mà vẫn giữ số thứ tự khung hình. Đặt `CHIMERA_WIN_FAST_OPEN=0` để dùng lại bước thử riêng trước lúc mở. Trong [24 phiên trình duyệt mới](reports/remote_windows_open_AI_20261218.json), thời gian trung vị tới lần xác nhận hình đầu giảm từ 811,75 xuống 586,30 ms ở 1920×1080 và từ 1.368,40 xuống 961,80 ms ở 960×540. Phép thử dùng ảnh Windows thật qua loopback và đảo thứ tự sáu lần cho mỗi kích thước. Nội dung màn hình có thể thay đổi giữa các lần.

Trên đường H.264 4:4:4 đã thương lượng `avcinit=1`, máy gửi có thể chuyển SPS/PPS trong gói `0x58` trước khung độc lập đầu tiên. Trình duyệt có tối đa hai giây để tái sử dụng bộ giải mã nếu cả kích thước và hai tập tham số trùng khớp. Khung gốc luôn giữ đủ thông tin, số thứ tự và yêu cầu xác nhận sau khi vẽ. Gói chuẩn bị không tiêu thụ lượt xác nhận. Đặt `CHIMERA_AVC_INIT=0` ở đầu phát để tắt riêng tối ưu này.

## Cảm ứng trên điện thoại

Trên Android và iPhone, chạm bánh răng rồi chọn **Cảm ứng nâng cao → Dùng kiểu cũ** nếu cần đối chiếu. Chọn **Bật nâng cao** để trở lại. Trình xem mở lại cùng tab, giữ máy đích, màn hình, trạng thái tạm dừng và khóa chỉ xem. Khi có bản nháp hoặc ảnh đính kèm, trang yêu cầu xử lý xong và đóng bàn phím trước khi đổi. Nội dung đang soạn không đi vào URL. Bản thử chỉ xem trên loopback ẩn nút này và chặn điều khiển ở máy chủ.

- **Chạm + Cuộn** là mặc định cho lần đầu mở Live trên thiết bị cảm ứng có điều khiển. Chạm nhanh một ngón lên ảnh để chọn. Vuốt cùng ngón để cuộn. Chạm để hãm quán tính sẽ không chọn nhầm. Mục tiêu chỉ được chọn khi nhấc đúng ngón trong 350 ms, độ dịch dưới 3 pixel CSS và tọa độ đích vẫn đúng trong cùng phiên. Đặt tay lâu, đổi màn hình, hủy hoặc chạm ngoài ảnh không phát cú nhấp.
- **Chạm** khi tắt nút **Cuộn** cho phép kéo thả trực tiếp bằng một ngón. Giữ yên để mở trình đơn chuột phải. Trang nhớ lựa chọn này qua `ch_tv_finger_scroll` và tôn trọng chế độ đã lưu trong `ch_tv_mode`. Người đã có thiết lập trước đó có thể bật **Cuộn** khi đang ở **Chạm** để dùng cách kết hợp.
- **Rê** để dùng màn hình như bàn di chuột. Có thể giữ nút trái hoặc phải bằng một ngón và di chuyển bằng ngón khác. Chạm nhanh hai lần rồi giữ để kéo. Nhả đúng một lần dù chuyển ứng dụng hoặc đổi chế độ khi đang kéo.
- **Cuộn** cho phép cuộn bằng một ngón. Ở chế độ Rê, nút này chỉ bật cuộn, chạm một ngón không chọn tại tọa độ tuyệt đối. Cũng có thể dùng hai ngón hoặc bật thanh cuộn ở cạnh phải. Nhấc tay khi đang vuốt để trang tiếp tục trượt, đặt tay lại để hãm. Nhấc tay sau khi giữ yên sẽ dừng. Hãm không tạo cú nhấp.
- **Thu phóng** bằng cách chụm hoặc tách hai ngón. Chạm hai lần bằng hai ngón để đổi mức phóng. Khi đang phóng to, nhấc một ngón và giữ ngón kia để dịch ảnh trong máy nhận. Ở chế độ chỉ xem, một ngón chỉ dịch phần ảnh đã phóng to.
- **Bàn phím** hỗ trợ gõ trực tiếp và soạn rồi gửi. Trong lúc bộ gõ tiếng Việt đang chọn dấu, trang đợi chuỗi đã xác nhận, chuẩn hóa NFC và chỉ gửi một lần. Enter để xác nhận ký tự chưa hoàn thành không tạo Enter ở máy đích. Đóng bình thường sẽ chuyển phần đã xác nhận. Tạm dừng, mất kết nối, khóa điều khiển và đổi máy hủy phần công việc chưa gửi.

[Phần xử lý cử chỉ](../chimera_tp/platform/remote_touch_ui.py) tính vận tốc bằng pixel CSS trên một chu kỳ 60 Hz. Bộ lọc có hằng số thời gian 23 ms. Khi ngón tay đi đều, trình xem ước lượng vận tốc từ tối đa 24 vị trí trong 100 ms gần nhất. Nếu đổi hướng hoặc không đủ mẫu, nó dùng vận tốc gần nhất đã lọc. Nhấc sau khi giữ yên từ 72 ms sẽ dừng. Khi các sự kiện di chuyển cách nhau trên 42 đến 180 ms, bộ lọc duy trì chuyển động đều nếu có ít nhất bốn điểm trong khoảng từ 60 ms, cùng hướng và khớp đường đi với sai số tối đa 1 pixel CSS. Nếu chỉ biết vị trí cuối ở sự kiện nhấc tay, khoảng cách trên 18 và dưới 72 ms có thể xác nhận vận tốc đã đo. Một điểm cuối đơn lẻ không tự tạo thêm vận tốc.

Khi trình duyệt gộp sự kiện, trình xem tách quãng ngón tay còn đi khỏi thời gian đứng yên. Mặc định phải có hơn 1 pixel CSS trên ít nhất một trục mới đủ phân biệt chuyển động với làm tròn tọa độ. Trên máy gửi được tọa độ lẻ, phần cuối từ trên 0,5 đến dưới 1 pixel cũng có thể được tính nếu cử chỉ đi dọc một trục, khoảng nhấc không quá hai chu kỳ 60 Hz và toàn bộ đoạn đo khớp đường thẳng trong sai số 0,125 pixel. Mức bù tối đa là 4,17 ms. Điểm cuối không tạo vận tốc mới. Thời gian còn lại vẫn dùng để hãm.

Trong [bản ghi Android](reports/remote_android_release_AJ_20261218.json), chuyển động cuối 0,6545 pixel mất 3 ms, sau đó ngón tay đứng yên 22 ms. Khi phát lại trên Chromium, đà đi được 45,93 pixel nếu tính cả 25 ms là thời gian hãm. [Bản sửa](reports/remote_android_release_AK_20261218.json) đạt 49,02 pixel, khớp phép thử gửi riêng sự kiện ở điểm cuối. Khi ngón dừng thật 50 ms, cả hai bản đều dừng sau 20,02 pixel. Đây là phép phát lại dấu thời gian của WebView trên trình duyệt máy tính.

Nếu hai hay nhiều lần khựng liên tiếp làm cửa sổ đo vận tốc thiếu điểm, trình xem giữ riêng tối đa 24 vị trí thật trong 240 ms. Khoảng trống tiếp theo phải không quá 180 ms, độ dời ít nhất 12 pixel CSS và mọi điểm phải khớp đường đi. Khi đổi hướng, đảo thời gian hoặc gián đoạn dài, trình xem bỏ chuỗi cũ. Lịch sử này chỉ dùng để kiểm tra chuyển động. Vận tốc lúc nhấc vẫn dựa trên các mẫu gần nhất.

WebView đôi khi giao hai sự kiện di chuyển và nhấc tay cách nhau chưa đến một chu kỳ 60 Hz dù dấu thời gian thiết bị cách nhau lâu hơn. Nếu lần di chuyển vẫn nằm trong hàng đợi khi ngón tay đã nhấc, trình xem kiểm tra thêm quãng đi cuối từ 2 pixel CSS. Khoảng ngừng thật vẫn được tính vào thời gian hãm. Khi phát lại [ba cú vuốt Android có sự kiện bị dồn](reports/remote_android_dispatch_AK_20261218.json), Chromium ghi nhận đà 0,01, 36,59 và 0,01 pixel CSS. [Sau sửa](reports/remote_android_dispatch_AM_20261218.json), các giá trị tương ứng là 24,18, 50,07 và 53,18 pixel CSS, trùng với phép gửi riêng điểm cuối. WebKit còn chênh tối đa 3,17 pixel CSS. Đây là phát lại trên máy tính với một ngón và cùng chuỗi thời gian, chưa đánh giá cảm biến điện thoại.

Từ bản AO, trình xem kiểm tra một chuỗi chạm từ khi ngón đầu tiên đặt xuống đến khi ngón cuối cùng nhấc lên. Chạm hai ngón một lần vẫn mở menu chuột phải sau 300 ms. Nếu ngón thứ nhất của lần chạm tiếp theo đặt xuống, trình xem dừng bộ hẹn giờ đó. Ở bản AP, trình xem dùng dấu thời gian thiết bị để xét khoảng cách từ khi nhấc hết ngón lần trước đến lúc đặt đủ hai ngón lần tiếp theo. Nếu khoảng cách dưới 300 ms, điểm giữa lệch dưới 46 pixel CSS và lần chạm sau kéo dài dưới 280 ms, ảnh đổi giữa 1× và 2,4×. Nhờ vậy người dùng có thể nhấc tay sau mốc 300 ms. Nếu đặt đôi ngón sau hạn, trình xem xử lý như lần chạm mới. Một lần chạm ba ngón ngắn vẫn nhấp chuột giữa. Vuốt, kéo, hãm đà, đổi ngón sau khi đã nhấc một phần hoặc thêm ngón sau khi phóng đều loại bỏ khả năng phát sinh nhấp chuột của nhóm. [Bộ thử trên Chromium và WebKit](../tests/test_remote_axis_browser.py) giữ lại các ca chạm hợp lệ, 8 ca từng phát lệnh thừa và tình huống nhấc muộn từng gây nhấp phải trên cả hai trình duyệt.

Nếu WebView dồn lần di chuyển cuối với lần nhấc sau một khoảng thiết bị từ 72 đến 180 ms, trình xem chỉ xét lại quán tính khi hai hàm xử lý chạy cách nhau tối đa một nhịp 60 Hz và lần di chuyển còn nằm trong hàng đợi lúc nhấc. Ngón tay phải đi thêm ít nhất 12 pixel CSS, khớp quỹ đạo trước đó và chứng minh được ít nhất 60 ms chuyển động. Phần thời gian dừng từ 72 ms vẫn hãm hoàn toàn. Trình xem bỏ qua thông tin này nếu ngón tay đã đổi hướng hoặc không có đủ mẫu đo.

Khi nhiều ngón rời màn hình, trình xem ghép các ngón vừa nhấc với các ngón còn lại để tính vị trí trung bình lần cuối. Sau khi phóng, ngón còn lại chỉ dịch ảnh cục bộ. Thanh cuộn, con lăn và thao tác kéo dùng cả vị trí máy gửi kèm sự kiện nhấc tay. Vị trí khác mã ngón, cũ hơn mẫu trước hoặc từ phiên khác không tạo thao tác mới. Nếu kéo dở bị hủy, trình xem nhả nút ở tọa độ đã xác nhận gần nhất trên phiên còn hoạt động.

Ở chế độ Rê, ngón thứ hai có thể giữ nút trái hoặc phải giữa lúc di chuyển. Nếu đang cuộn, ngón đầu chuyển sang rê tại vị trí hiện tại. Nhấc một ngón khác trên cùng nút không tự động nhả nút đang giữ. Khi thanh chuột ẩn hoặc đã thu gọn, quán tính vẫn hoạt động và bỏ qua phần vẽ rãnh con lăn.

Khi đang trượt, mỗi lần vẽ chỉ tiến tối đa hai bước 60 Hz. Nhịp vẽ quyết định quãng đi. Khoảng cách thực giữa các lần chạy hàm xử lý quyết định khi nào nên ngừng. Trong một lượt Android 15, hai dấu thời gian dựng khung lệch 216,67 ms trong khi hai lần chạy chỉ cách nhau 95 ms. Ca kiểm tra đối nghịch đặt khoảng nghỉ thật 232 ms nhưng hai khung chỉ lệch 17 ms. Một lần lỡ nhịp dưới hoặc bằng 180 ms có thể tiếp tục trong đúng phiên còn hiển thị và có quyền điều khiển. Hãm, chuyển tab, mất quyền hoặc gián đoạn lâu hơn sẽ hủy phần quán tính. Thử phát lại ở 60, 90 và 120 Hz kiểm tra phép tính quãng đường. Nó không đo tần số cảm biến và tốc độ hiển thị vật lý của điện thoại.

Ở chế độ nâng cao, chuột trên WebSocket gộp các chuyển động liên tiếp với khoảng cách tối thiểu 8 ms. Vị trí đi kèm nút nhấn được ưu tiên. Cuộn giữ phần lẻ tới mẫu sau. Giao thức cũ giới hạn 276 đơn vị mỗi trục mỗi gói và tránh bội số 120 dành riêng cho bánh xe. Với giao thức pixel, giới hạn là 180 pixel màn hình đích mỗi trục mỗi gói. Bộ đệm tích lũy giới hạn ở tám gói. Khi trở lại trang, chỉ luồng đang phát mới tự nối. **Tạm dừng** giữ hiệu lực qua đổi tab, chuyển ứng dụng và đổi máy. Mỗi lần khởi động có số phiên riêng để tránh phản hồi cũ của Turbo hoặc MJPEG khởi động lại hình.

Bố cục tận dụng phần lề ngoài ảnh cho nút điều khiển ở chiều ngang khi có chỗ. Nếu hàng nút dài hơn màn hình, vuốt ngang trên hàng để xem những nút tiếp theo. Thao tác đó chỉ dịch thanh công cụ. Khi mở bàn phím, trang tính phần còn nhìn thấy theo `visualViewport` và vị trí bàn phím nếu trình duyệt cung cấp. Nó giữ cỡ chữ bằng cách giữ chiều rộng ảnh trước khi gõ trong giới hạn phóng 5 lần, ưu tiên giữ con trỏ trong phần còn thấy. Đóng bàn phím sẽ khôi phục khung nhìn. Xoay màn hình giữ điểm giữa trong giới hạn ảnh và hủy cử chỉ cũ.

Trên iPhone, trang dành chỗ cho tai thỏ và thanh Home bằng [các biến vùng an toàn của WebKit](https://webkit.org/blog/7929/designing-websites-for-iphone-x/). Khi mở bàn phím, mép trên dùng giá trị lớn hơn giữa vùng an toàn và vị trí cửa sổ còn nhìn thấy. Chế độ ngang có thể thu tối đa 5% chiều cao khả dụng để dành chỗ cho thanh nút hai bên khi đủ rộng. Kéo cụm phím chuột tới sát cạnh vẫn giữ được tay nắm và nút thoát. [Bài thử bố cục](../benchmarks/check_remote_safe_area.py) thay giá trị của các biến này bằng dữ liệu mô phỏng để kiểm tra vị trí và vùng bấm sau khi xoay. WebKit chạy trên Windows chỉ là phép thử tương thích. Cần iPhone để đo bàn phím hệ thống và tốc độ quét màn hình thực.

### Cách cuộn trên máy nhận cảm ứng

Mở bánh răng ở chế độ nâng cao với máy Linux hỗ trợ cuộn theo pixel. **Cách cuộn** chỉ hiện khi phiên đã được phép điều khiển và hai đầu đã xác nhận tính năng. Tùy chọn lưu trong bộ nhớ của trang theo từng máy. Đổi tùy chọn hủy phần vuốt và quán tính còn lại.

- **Văn bản** là mặc định. Chọn khi ứng dụng nhân khoảng cuộn với kích thước trang, chẳng hạn cửa sổ GTK 3.24.52. Mức bù dùng kích thước màn hình làm ước lượng kích thước trang. Một khung cuộn nhỏ trong cửa sổ có thể đi ngắn hơn quãng tay.
- **Ứng dụng GTK 4** bù hệ số 2,5 đã đo trên `GtkScrolledWindow` 4.22.4. Dù báo `GDK_SCROLL_UNIT_SURFACE`, cửa sổ này vẫn nhân quãng đường với `MAGIC_SCROLL_FACTOR`. Trình xem chia cho 2,5 trước khi làm tròn, cho cả lúc vuốt và lúc trượt tự do. Trong [phép thử trên W](reports/remote_mobile_travel_W_20261217.json), sai số lớn nhất sau khi dừng là 0,027 pixel CSS cho GTK 4 và 0,070 pixel CSS cho GTK 3 ở đúng cấu hình tương ứng.
- **Theo pixel** chuyển quãng đường tới ứng dụng nhận pixel trực tiếp. Dùng tùy chọn này trên cửa sổ GTK 4 nói trên làm trang đi xa gấp 2,5 lần. Tùy chọn phù hợp còn tùy ứng dụng và kích thước vùng cuộn.
- **Kiểu cũ** giữ cách chuyển đổi trước V. Phiên thiếu xác nhận dùng cách này tự động. Để tắt trên máy gửi, đặt `CHIMERA_PIXEL_SCROLL=0` cho tiến trình thử và kết nối lại. Trang xem trước không cung cấp điều khiển.

Các quan hệ đơn vị được kiểm tra ở [Mutter 50.1](https://github.com/GNOME/mutter/blob/50.1/data/dbus-interfaces/org.gnome.Mutter.RemoteDesktop.xml), [GtkScrolledWindow 3.24.52](https://github.com/GNOME/gtk/blob/3.24.52/gtk/gtkscrolledwindow.c) và [GtkScrolledWindow 4.22.4](https://github.com/GNOME/gtk/blob/4.22.4/gtk/gtkscrolledwindow.c). Trình xem chiếu chuyển động lên từng trục của ảnh theo tỷ lệ và mức phóng hiện tại. Nó không đọc tên cửa sổ hay dữ liệu trợ năng của ứng dụng.

WebSocket di động đề nghị `axis=1` khi có `switch=1` hoặc `surface=1`. Worker Linux gửi ba byte `57 01 01` trước khung đầu, không chiếm lượt ACK của ảnh. Chỉ phiên đã xác nhận mới dùng gói 10 byte `>BBhhhh` gồm mã `0x05`, kiểu 0 hoặc 1, hai độ dịch tính theo 1/16 pixel và tọa độ X, Y. Cặp tọa độ −32768 dùng vị trí con trỏ hiện tại. Với kiểu 0, worker đổi quãng đường sang đơn vị trục bằng hệ số `10 / max(10, extent ** (2/3))`. Kiểu 1 chuyển quãng đường trực tiếp. Không chuyển bội số 120 của gói này thành nấc bánh xe. Gói không hợp lệ bị bỏ qua. Thay phiên hủy xác nhận cũ, không chuyển lệnh đang chờ sang HTTP hoặc máy khác.

## Vấn đề và hướng xử lý

Kết quả 41, 63 và 68 ms trong ghi chú ban đầu dừng tại thời điểm khung kế tiếp đi tới Chrome. Khung đó có thể chưa mang kết quả của phím vừa gõ. Ping WebSocket chỉ đo vòng khứ hồi. Trong WebCodecs, việc xếp lệnh giải mã và việc nhận một VideoFrame là hai thời điểm khác nhau theo [W3C WebCodecs, bản thảo ngày 19-11-2026](https://www.w3.org/TR/2026/WD-webcodecs-20261119/). Vì vậy việc giải phóng chỗ gửi ngay sau `decode()` có thể để khung chờ bên trong trình duyệt.

Hai nguyên tắc tham khảo là điều chỉnh chất lượng theo đường truyền trong [thanh công cụ TeamViewer Classic trên Windows](https://www.teamviewer.com/en/global/support/knowledge-base/teamviewer-classic/remote-control/in-session-features/remote-session-toolbar-on-windows/) và đánh giá riêng văn bản, hình ảnh và tải máy theo [hướng dẫn tối ưu Remote Desktop Session Hosts của Microsoft](https://learn.microsoft.com/en-us/windows-server/administration/performance-tuning/role/remote-desktop/session-hosts). Bài đo ban đầu ở đây so sánh hai cấu hình CHIMERA. [Đối chứng riêng với Microsoft RDP](REMOTE_DISPLAY_COMPARISON.md) dùng desktop GNOME cô lập. Chưa đo đối đầu trực tiếp với TeamViewer.

### Gửi và nhận

- [Điều tiết từng phiên](../chimera_tp/platform/remote_video.py) giữ tối đa hai gói hình chưa xác nhận. ACK cộng dồn chỉ được nhận nếu số thứ tự có trong cửa sổ, kể cả lúc chuyển từ 65535 sang 0. Hết 12 giây mà vẫn nợ ACK khi chờ, phiên kết thúc để kết nối lại. Không tạo ACK giả khi hết thời gian.
- [Bộ nhận](../chimera_tp/platform/remote_video_ui.py) ghép timestamp với đúng khung, vẽ ngay khi WebCodecs trả khung 4:4:4 ở phiên desktop hiện trên màn hình và ghép các mảnh ảnh theo thứ tự nhận. Với video Lab 4:2:0, khung đầu tiên, khung xác nhận đổi chế độ và khung sau ít nhất 80 ms không vẽ được đưa ngay lên canvas khi tab hiện. Các khung 4:2:0 liên tục vẫn đi theo `requestAnimationFrame`. Khung bị thay thế được đóng. Gói sai được giải phóng để lấy khung đầy đủ mới. Khi sửa ảnh nền theo dải, mỗi dải được ACK sau khi vẽ vào bộ đệm ngoài màn hình. Chỉ ảnh hoàn chỉnh mới được đưa lên bề mặt xem và tính một khung đã vẽ. ACK cho biết phía xem xử lý xong gói. Phép đo phím bên dưới kiểm chứng riêng kết quả bằng điểm ảnh.
- [Bộ mã hóa Linux](../chimera_tp/platform/linux_video_stream.py) chờ có chỗ gửi và tới thời điểm được phép phát rồi mới lấy mẫu mới nhất. Khi chuyển từ sửa vùng sang video, worker bỏ tham chiếu tới ảnh nền cũ trước khi khởi động codec. Khi đóng FFmpeg, luồng ghi đóng đầu vào để báo hết dữ liệu. Chỉ dừng cưỡng bức tiến trình con riêng nếu quá hạn. [Bộ chụp PipeWire](../native/chimera_pipewire/capture.c) nhận vùng nhớ BGRX từ phiên Mutter, giữ mẫu mới nhất và trả bộ đệm trước khi nén. Nếu không thể dùng đường này thì chuyển sang GStreamer. Khi màn hình đủ nhỏ, [x264](../native/chimera_x264/encode.c) nhận trực tiếp BGRX, xuất 4:4:4 GBR với một khung mỗi lần gọi. Chỉ khởi động FFmpeg khi cần co ảnh, đổi định dạng hoặc khi đường native không sẵn sàng. FFmpeg nhận một lần ghi hoàn chỉnh cho từng mẫu và trả một đơn vị video. Hai luồng đọc/ghi cho phép phát hiện cả trường hợp tiến trình con ngừng đọc. Bỏ `+nobuffer` trên đầu vào rawvideo vì trong thử nghiệm mẫu đầu bị mất. Vẫn giữ `+flush_packets` ở đầu ra. Không gửi bản sao mỗi khung để đẩy hàng đợi. Khi đổi kích thước, bitrate, FPS hay chroma, khởi động lại theo cấu hình mới và bắt đầu bằng khung độc lập.
- [Bộ gửi Windows](../chimera_tp/platform/h264_stream.py) ưu tiên NVENC gốc khi có thể dùng trực tiếp màn hình đã chọn. Việc dò bộ mã hóa FFmpeg chỉ chạy khi cần. [Tiến trình chụp tách biệt](../chimera_tp/platform/windows_video_worker.py) chỉ nhận cấu hình hình ảnh, ACK và yêu cầu khung mới. Các tác vụ điều khiển và clipboard giữ nguyên đường xử lý riêng.
- Nếu thiếu hoặc mất bộ mã hóa, phiên có thể tiếp tục bằng ảnh vùng. Trình duyệt phát hiện thiếu ảnh gốc, gói sai, decoder treo hoặc callback của phiên cũ. Nó yêu cầu khung gốc lại và có thể hạ từ 4:4:4 sang 4:2:0 rồi chuyển sang ảnh vùng. Đổi màn hình mở lại phiên vì luồng PipeWire gắn với một màn hình.

### Chọn dữ liệu để truyền

[Phát hiện vùng dịch chuyển](../chimera_tp/platform/remote_scroll.py) dùng chữ ký dòng hoặc các đoạn mẫu để đề xuất độ dịch. Sau đó so sánh byte của toàn bộ phần tái sử dụng. Khi cuộn dọc, các phần sai khác, thanh cuộn và mép mới lộ được sửa bằng PNG. [Hai cột](../chimera_tp/platform/remote_panes.py) có thể cuộn ngược chiều nhau. [Lia ngang](../chimera_tp/platform/remote_pan.py) cho phép một vài vùng phủ nhỏ nếu bộ gửi xác minh toàn bộ phần còn lại và gửi ảnh sửa. Kéo chéo chỉ sao chép nếu toàn bộ phần giao trùng khớp. Thư viện native dùng dấu vân tay của từng dòng để tìm ứng viên, đối chiếu byte rồi mới cho phép sao chép. Khi không tìm được hướng dịch hoặc vùng sửa tốn quá nhiều byte, phiên dùng video. Sửa chữ nhỏ dùng PNG tối đa 16 KiB. Một lần dịch ảnh có tối đa 64 KiB và hạ tiếp theo ngân sách đường truyền. Việc sửa trên canvas không thay đổi chuỗi dự đoán nội bộ của H.264. Cả hai phía chờ hoàn tất ảnh nền khi đổi giữa video và lệnh sao chép.

[Gõ và sửa chữ](../chimera_tp/platform/remote_damage.py) có thể chỉ cần một dải nhỏ. Bộ chụp kiểm tra toàn bộ phần ngoài dải trước khi giữ tối đa 160 dòng với ảnh nền thuộc sở hữu của worker. Khi nhấc tay khỏi bàn phím, màn hình không cần giữ con trỏ đến bộ đệm PipeWire đã trả. Ở trình xem Lab, phím ASCII đơn, không lặp và không trong lần ghép chữ có thể gửi ngay nếu đường truyền đang rảnh. Các lượt gõ dấu, thay thế và xóa tiếp tục được gộp để tránh tách rời thao tác của bộ gõ.

[Phân mảnh PNG/JPEG](../chimera_tp/platform/remote_tiles.py) giới hạn mỗi gói ở 6 MiB kể cả tiêu đề. Code 1:1 dùng PNG gốc, có thể tạm dùng JPEG trong chuyển động lớn và gửi lại PNG sau khoảng 120 ms yên. Trong Auto 4:4:4 trên Linux, sau khoảng 350 ms yên có thể sửa bằng PNG gốc nếu kích thước phù hợp với giới hạn người dùng. Windows hỗ trợ bước này khi dùng tiến trình riêng với NVENC 4:4:4 gốc. Mỗi dải tối đa 32 KiB, tổng tối đa 640 KiB, kích thước tối đa 2,5 triệu điểm ảnh và tối thiểu 2 giây giữa hai lượt bắt đầu sửa. Chuyển động lớn hủy lượt sửa dở. Trên Linux, nếu chữ hoặc con trỏ nhập thay đổi trong lúc ghép dải, máy gửi chèn một bản vá PNG nhỏ và lấy dữ liệu mới cho những dòng chưa gửi. Trình xem vẽ thay đổi lên ảnh đang thấy và cả ảnh đang ghép. Sau khi khôi phục độ phân giải gốc, gõ tiếp vẫn dùng ảnh này dù bộ mã hóa video còn ở độ phân giải thấp. Với ảnh nhiễu hoặc vượt ngân sách, trình xem giữ ảnh video gần nhất. Khi mọi dòng của ảnh video đã được thay thế bằng pixel PNG sau khi cuộn, bỏ lượt sửa thừa. Nhãn PNG 1:1 mô tả bộ đệm RGB gốc, dù màn hình thiết bị có thể đang hiển thị thu nhỏ.

Auto chỉ lấy mẫu thời gian phát → ACK trên các cập nhật liên tiếp. Ảnh khóa, ảnh sửa chữ nhỏ và dải tĩnh không làm giảm chất lượng. Năm mẫu từ 105 ms trở lên cho phép giảm một mức. Các gói lớn chậm lặp lại có thể bỏ qua bước trung gian để hạn chế số lần buộc tạo ảnh khóa. Giữa hai lần giảm phải cách ít nhất 1,8 giây. Tăng trở lại từng mức khi có ít nhất 36 mẫu tốt không quá 60 ms liên tiếp, kéo dài ít nhất 4 giây và cách lần thay đổi trước 6 giây. Các mức là trần, không phải cam kết FPS hoặc băng thông. Mức nghẽn nhất giới hạn 1280 pixel chiều ngang, 24 FPS và 2.200 kbit/s ở lớp điều khiển. NVENC gốc có sàn riêng 2.400 kbit/s. H.264 sử dụng VBV nên kích thước một khung khóa có thể vượt mức trung bình.

### Chỉnh sửa chữ và khởi động video trên bản M

Trong chế độ Code đã thương lượng, bộ chụp có thể giữ dải chữ sau khi ảnh nền đã chính xác. Khi nền còn chờ sửa JPEG, đổi kích thước, cần ảnh gốc mới hoặc có thay đổi ngoài dải, worker dùng lại toàn khung. Bộ nhận giữ tối đa 32 ảnh PNG nhỏ cho mỗi phiên, mỗi ảnh tối đa 2.048 điểm và 2.048 byte dữ liệu nén. Chỉ tái dùng khi kích thước và mọi byte nén trùng nhau. Đổi màn hình hoặc thay toàn bộ nền sẽ giải phóng ảnh cũ. Hai bộ đếm `cachedTiles` và `tileCacheHits` cho biết kích thước và số lần dùng lại.

Trong Auto 4:4:4 trên Linux, sau một khoảng yên, máy gửi ước lượng độ dễ nén bằng các dòng mẫu. Nếu PNG vừa giới hạn, nó có thể sửa trọn ảnh chỉ với một gói. Giới hạn phần PNG là giá trị nhỏ nhất giữa 256 KiB, 22 lần bitrate tính theo kbit/s và ngân sách gói trừ 34 byte. Nếu ảnh không vừa, bộ phát vẫn áp dụng giới hạn của đường sửa theo dải.

- [Gõ trong Code](reports/remote_code_M_20261217.json) so sánh 10 cặp trên WSL, mỗi bên sửa 40 lần trong mỗi cặp. Thời gian CPU trung vị giảm từ 50,30 xuống 32,09 ms. Khối lượng điểm ảnh cần sao chép giảm từ 167.854.080 xuống 6.556.800 byte. Cả 840 ảnh phát lại đều khớp RGB.
- [Sửa ảnh tĩnh](reports/remote_repaint_M_20261217.json) dùng 32 hình và 6 vòng đảo thứ tự. Tổng số gói của bộ 32 hình giảm từ 422 xuống 162, số byte từ 7.833.228 xuống 6.732.445. Tổng thời gian CPU theo trung vị từng hình giảm từ 371,19 xuống 303,56 ms. Có 9 hình tăng CPU và một hình tăng dung lượng. Đủ 384 ảnh phát lại chính xác.
- [Bộ nhớ đệm trên Chrome](reports/remote_glyphs_M2_20261217.json) giảm số lần giải mã trong bài sửa mã nguồn từ 960 xuống 232. Với 960 ảnh độc lập, cả hai đều giải mã 960 lần và trung vị tới ACK tăng từ 0,82 lên 0,85 ms.
- [Ảnh hưởng của hiệu ứng Live](reports/remote_canvas_effects_M_20261217_metrics.json) được đo trên Chrome với cùng gói loopback, 6 vòng đảo thứ tự. Máy tính có `video=lab` tắt nền động, hiệu ứng vào trang và một số bộ lọc làm mờ trong tab Live. Cờ `willReadFrequently` áp dụng trên canvas 2D desktop. Vẫn giữ cơ chế đồng bộ mặc định của canvas. Hiển thị khi nhập liệu sử dụng viền thay cho bóng đổ. Điện thoại và đường dẫn cũ giữ giao diện trước đó.

Riêng H.264 4:4:4 ở thử nghiệm hiệu ứng, trung vị các lượt tăng từ 23,27 lên 28,42 FPS. P99 từ lúc gửi gói tới ACK giảm từ 542,10 xuống 108,98 ms. Khoảng ngắt lớn nhất giữa các lần gọi `requestAnimationFrame` giảm từ 636,30 xuống 212,75 ms theo trung vị. Với PNG, khoảng ngắt này giảm từ 568,80 xuống 124,40 ms, nhưng FPS giảm nhẹ từ 59,16 xuống 58,98 và thời gian gói đầu tăng từ 21,65 lên 24,08 ms. Mỗi phép so sánh dùng cùng ảnh đầu vào, băm RGB ảnh cuối giống nhau. Thời gian tới callback vẫn chưa đo được lúc màn hình phát sáng. Xem [đặc tả canvas ngày 17-12-2026](https://html.spec.whatwg.org/multipage/canvas.html) về giới hạn của gợi ý `desynchronized` và nguy cơ xé hình.

### Phóng to và chi phí bộ nhớ

Yêu cầu `0x16` chỉ đọc vùng đã chọn trên ảnh thuộc sở hữu của worker. Khi nền là ảnh gốc kèm dải chữ, bộ gửi lấy đúng các dòng cần thiết từ từng phần. Mã kiểm tra vùng bao gồm vị trí, kích thước và các kênh màu hiển thị. Di chuyển giữa hai vùng cùng màu vẫn gửi tọa độ mới. Thay đổi byte đệm X của BGRX không buộc vẽ lại. Gói `0x49` có giới hạn 6 MiB kể cả tiêu đề 10 byte. Nếu PNG vượt 1.400 KiB, bộ gửi thử JPEG 4:4:4 ở cùng kích thước với chất lượng 96, 88, 78 rồi 65. Sau khi xử lý, luồng phóng to thả tham chiếu đến ảnh. Cổng thử chỉ xem không nhận lệnh phóng to từ máy khách.

[Bài kiểm tra lấy mẫu](../benchmarks/bench_display_pacing.py) so hai bộ điều khiển K2 và L trên cùng thư viện WSL với nguồn Cairo 1366×768. Mỗi cặp gửi 46 khung, 1.744.876 byte và cùng SHA-256. [Toàn bộ 10 cặp](reports/remote_pacing_L_20261217.json) có 91 lần sao chép trước khi sửa và 46 lần sau khi sửa. CPU trung vị giảm từ 272,874 xuống 247,301 ms. Mức tăng đỉnh bộ nhớ trong tiến trình thử giảm từ 39.860 xuống 35.676 KiB. Bài này dùng x264 một luồng, 8.000 kbit/s, nhịp nguồn mô phỏng 60 Hz, trần 30 FPS và ACK mô phỏng sau 5 ms. Đối chứng tốc độ với RDP dùng tiến trình riêng và thời gian thực.

### Máy cảm ứng, WebKit và cập nhật vùng nhỏ từ P đến U

**P, Q và R.** Đường xử lý cuộn tránh nạp Pillow khi dải lớn đã vượt giới hạn. Bộ dò vùng thay đổi thu hẹp đến điểm ảnh ở hai mép, gộp những dòng gần nhau, đồng thời kiểm tra lại các vùng sửa trước khi gửi. Sau khi dịch nội dung, nếu dải vừa lộ ra trùng phần cũ, máy gửi có thể sao chép thêm lần nữa rồi vá những điểm khác bằng PNG. Dò khớp dùng mẫu để tìm ứng viên, sau đó so sánh toàn bộ dữ liệu. Bên nhận chỉ thực hiện phép sao chép thứ hai khi đã thương lượng `repeat=1`, ảnh nền đã xác nhận đúng màu và vùng nguồn nằm trong kết quả hợp lệ của phép dịch thứ nhất. Trường hợp hai cột cuộn độc lập vẫn giữ quy tắc hai vùng không chồng lấn.

**S và T.** Ở Auto trên máy cảm ứng có WebCodecs, `tiles420=1` cho phép giữ nền PNG gốc khi có đủ băng thông và chuyển sang H.264 4:2:0 khi chuyển động mạnh. Không vá từng vùng PNG trực tiếp lên WebGL 4:2:0. `columns=1` cho phép tối đa tám cột PNG tạo thành một nền đầy đủ. Máy nhận kiểm tra từng mép cột, kích thước và giải mã hết trước khi thay nền. Nếu chỉ có ảnh vùng, `surface=1` đi cùng `codec=tile`, `lossless=1` và `copyrect=1`. Phản hồi `56 01 01 00 00` ở hệ thập lục phân xác nhận đường này trước ảnh đầu. Nó không cấp quyền gửi `0x18` để đổi codec. Máy cũ vẫn nhận ảnh vùng thường. Chuỗi cập nhật nhỏ được theo dõi riêng với ảnh toàn màn hình chia dải. Mảnh sai thứ tự hoặc đổi hình học giữa chừng sẽ yêu cầu ảnh gốc. Không dùng JPEG chưa sửa làm nền sao chép chính xác.

**U.** Với phiên chỉ dùng ảnh vùng đã xác nhận, trình xem có thể dùng `DecompressionStream` cho PNG RGB 8 bit nhỏ có đúng một IDAT, không có cấu hình màu riêng và không dùng lọc dự đoán. Mỗi vùng giới hạn 32.768 điểm ảnh, dữ liệu PNG tối đa 65.536 byte. Một gói dùng tối đa tám bộ giải nén với tổng ngân sách 65.536 điểm ảnh. Kiểm tra CRC, kích thước khai báo và kích thước thật sau giải nén trước khi đưa vào ImageData. Khi không có API tương ứng hoặc ảnh dùng dạng PNG khác, trình xem gọi bộ giải mã trình duyệt. Gói hỏng giữ nguyên ảnh cũ và yêu cầu nền mới. Chỉ số `window.__chimeraWSStats.rgbPatches` đếm các vùng đã vẽ theo cách này. `tileCacheHits` đếm những vùng dùng lại ảnh đã giải mã, tối đa 32 ảnh nhỏ trong bộ nhớ đệm.

Trên Mutter, [mã khởi tạo EIS](../chimera_tp/platform/linux_keyboard.py) chuẩn bị cả con trỏ lẫn bàn phím. Khi chụp bằng PipeWire native, thao tác di chuyển đi kèm lần nhấn có thể được đưa lên cùng kết nối D-Bus trước khi chờ kết quả. Tối đa bốn lời gọi bất đồng bộ, mỗi lần hoàn tất đều lấy kết quả bằng `call_finish` theo [Gio.DBusConnection.call, API 2.0](https://docs.gtk.org/gio/method.DBusConnection.call.html). Lệnh nhả nút vẫn đợi phản hồi. Không tự động phát lại lần nhấn nếu kết quả đến muộn. Để đối chứng từng phần, đặt `CHIMERA_POINTER_PIPELINE=0` hoặc `CHIMERA_EIS_POINTER=0` ở worker thử rồi mở phiên mới.

### Ảnh nhỏ trong Auto và các vùng lặp lại

Auto có thể dùng cùng bộ giải nén RGB khi đã xác nhận nền PNG đủ kích thước. `repeat=1` cho phép một lệnh sao chép bổ sung để lấp phần mới lộ ra khi cuộn. Nguồn phải nằm hoàn toàn trong vùng vừa dịch. Máy phát kiểm tra từng dòng, tìm các cột khác nhau rồi sửa bằng PNG. Trình xem chỉ thực hiện hai lệnh sao chép sau khi mọi vùng sửa đã được kiểm tra và giải mã.

Khi có cả `atlas=1` và `repeat=1` trong phiên tương thích, 3 đến 16 vùng rời nhau có thể dùng chung một PNG. Vùng thứ ba trong gói `0x54` có tọa độ đích đặc biệt `65535,65535` và kích thước ảnh chung. Mỗi chiều tối đa 512, tổng tối đa 32.768 điểm ảnh. Phần dữ liệu bắt đầu bằng hai byte ASCII `AR`, phiên bản 1, số vùng rồi các bộ `x, y, w, h, sx, sy` gồm sáu số 16 bit không dấu big-endian. Bốn byte CRC32 của phần mô tả đứng trước PNG. Các điểm ảnh đệm màu đen. Tọa độ nguồn và đích phải trong giới hạn, không trùng vùng. Gói tối đa 65.536 byte, kể cả tiêu đề. Nếu không xếp vừa, máy phát dùng các PNG rời trong giới hạn cũ. Phía nhận yêu cầu ảnh mới khi mô tả, kích thước, CRC hoặc ảnh bị lỗi. Để tắt trên máy gửi, đặt `CHIMERA_REPAIR_ATLAS=0` cho worker thử. Xem `repairAtlases` và `atlasRects` trong `window.__chimeraWSStats`.

[Phát lại 480 cặp ảnh cuộn trên WSL](reports/remote_display_repairs_Z_20261217.json) cho 477 cặp khớp RGB toàn ảnh ở cả hai cách. Ba cặp còn lại đều chuyển cảnh khi trở về đầu trang và cần đường xử lý toàn khung. Số PNG giảm từ 3.426 xuống 489, dung lượng từ 2.721.176 xuống 2.464.573 byte, tổng CPU dò cuộn và mã hóa từ 820,635 xuống 730,766 ms. Thời gian CPU tính cả ba lần dò không khớp. Số byte chỉ tính các cặp mã hóa được bằng cơ chế này. Phép thử không bao gồm chụp, đường truyền hay trình duyệt. Chạy lại trên Linux bằng `python -B -m benchmarks.bench_display_repairs --frames 120 --out <đường-dẫn-mới.json>` với thư viện PipeWire native, Pycairo và Pillow.

### Dò lại khoảng cuộn dọc

Máy phát giữ tối đa ba khoảng dịch dọc gần nhất của từng bề mặt. Trước khi dò toàn bộ, nó thử 15 dòng phân bố trên ảnh, bỏ 16 điểm ảnh ở mỗi mép ngang. Một ứng viên duy nhất cần ít nhất bốn dòng khớp và ít nhất 75% số dòng đã đổi. Máy phát vẫn đối chiếu toàn bộ vùng chồng lấn, sửa các điểm khác biệt và kiểm tra giới hạn byte. Khi thất bại, nó tiếp tục tìm chuyển động ngang, dọc hoặc hai vùng độc lập. Lịch sử chỉ chứa số nguyên, không giữ thêm ảnh.

[Đo trên 412 cặp ảnh 1366×768](reports/remote_display_motion_Z_20261218.json) bằng WSL với hai thứ tự xen kẽ cho kết quả cùng gói trong 352 cặp, khớp RGB khi dựng lại. Có 60 lần cả hai nhánh đều chuyển sang đường xử lý khác. Trên 192 lần cuộn đều, CPU của hàm `motion_tiles` giảm từ 265,741 xuống 197,301 ms. Trên 29 lần thay tốc độ và đảo chiều, CPU giảm từ 37,492 xuống 32,378 ms. Toàn bài giảm từ 525,629 xuống 444,624 ms. Phần hai cột tăng từ 72,137 lên 72,467 ms. Kết quả không gồm thời gian chụp, mã hóa video dự phòng, mạng hay máy nhận. Đo lại với `python -B -m benchmarks.bench_display_motion --frames 48 --out motion.json` từ gốc bản dựng Linux có thư viện PipeWire, Pycairo và Pillow.

### Tương thích giao thức

Giữ nguyên định dạng cơ sở `0x48` cho H.264, `0x54` cho ảnh vùng và `0x14 + seq:u16` cho ACK. Trong `0x48`, bit `0x10` xác nhận máy gửi điều chỉnh chất lượng theo ACK và bit 5–6 cho biết mức 0–3. Trình xem chỉ dùng bộ điều chỉnh RTT cũ trong Auto khi máy gửi chưa quảng bá bộ điều chỉnh mới.

Trong `0x54`, ba bit thấp lần lượt chỉ ảnh đầy đủ, ảnh nét và PNG. `0x08` báo còn mảnh, `0x10` báo mảnh tiếp theo. Máy nhận cũ có thể vẽ độc lập từng ảnh. Chỉ khi thương lượng `copyrect=1` mới dùng `0x20` để sao chép, `0x40` để giữ bộ giải mã H.264 và `0x80` để xác nhận tất cả dòng đã được phủ bằng ảnh gốc. Với lệnh sao chép, mô tả đầu tiên là hình chữ nhật đích, nội dung bốn byte chứa tọa độ nguồn `x,y` kiểu `u16` big-endian. Có thể có một lệnh sao chép dọc thứ hai ở cột không chồng lấn. Sau đó là các ảnh PNG. Trình xem xác nhận giới hạn và giải mã các mảnh trước khi sửa bề mặt.

Gói `0x11` cập nhật chất lượng, còn `0x15` báo lỗi cần ảnh gốc. Worker Linux dùng số lần làm mới nội bộ để đổi cấu hình ngay cả khi desktop không phát khung mới. Sau khi nhận nền đầy đủ có cờ `0xc7`, trình xem có thể đổi Auto và Eco ngay trong phiên. Trình xem giữ khung hợp lệ cuối cho đến khi đã kiểm tra kích thước và giải mã xong nền thay thế. Các máy chưa xác nhận tính năng vẫn thương lượng lại bằng kết nối mới.

Với `switch=1`, worker Linux gửi thông báo 5 byte `0x56, version=1, mode, seq:u16` theo thứ tự byte mạng. Thông báo năng lực đầu tiên có mode 0 và seq 0, đến trước gói ảnh đầu tiên. Trình xem gửi đúng hai byte `0x18, mode`, trong đó 1 là Code, 0 là video. Worker chờ xác nhận hết ảnh trước, báo lại chế độ kèm số thứ tự cuối, sau đó dùng lại lượt chụp hiện tại. Thông báo không chiếm chỗ trong cửa sổ hai gói. Trình xem giữ ảnh cũ tới khi nền mới giải mã đủ, kiểm tra các dải liền hàng và hoãn cấu hình mới nhất cho tới khi đổi xong. Sau 3 giây chưa xác nhận, trình xem mở kết nối mới. Máy gửi cũ vẫn dùng đường thương lượng lại. Nếu codec hỏng, worker dùng ảnh vùng cho phần còn lại của kết nối.

### Nhịp chụp, màu sắc và giải mã trên điện thoại

[CapturePacer](../chimera_tp/platform/remote_video.py) giữ thời hạn chụp khi độ trễ sao chép nhỏ hơn hoặc bằng 10% chu kỳ và tối đa 3 ms. Khi trễ lâu hơn, lịch bắt đầu lại từ mẫu vừa lấy. Không gửi bù các khung cũ. Bài thử 61 khung lấy một nửa mẫu của nguồn 60 Hz. Nếu luôn cộng chu kỳ vào thời điểm sao chép xong, chi phí 0,85 ms làm lệch một mẫu ở khung số 20 và 2,2 ms làm lệch ở khung số 8, tính từ 0. Đặt `CHIMERA_CAPTURE_PACING=0` để thử lại lịch cũ.

Trên Linux, [worker x264](../chimera_tp/platform/linux_x264.py) dùng cùng thư viện cho YUV 4:4:4 và 4:2:0. Mã [chuyển màu](../native/chimera_x264/encode.c) dùng BT.709 dải giới hạn và dùng lại vùng nhớ I444 hoặc I420. Chỉ nhánh 4:2:0 lấy trung bình màu trên khối 2×2. Bản SSSE3 xử lý phần đủ rộng. Phần đuôi và máy không hỗ trợ SSSE3 dùng mã vô hướng. [Kiểm tra C](../tests/test_x264_pixels.c) đối chiếu 1.956.000 điểm ảnh ở 15 chiều rộng và 30 khung mã hóa. Bản này chạy trong worker. Daemon thường trú không phải nạp x264. Bản thư viện chỉ có hàm 4:4:4 vẫn dùng được. Khi máy nhận giảm kích thước, đường truyền bị nghẽn hoặc thiếu hàm mới, worker có thể quay lại FFmpeg. Đặt `CHIMERA_X264_MOBILE=0` để tắt riêng nhánh di động.

Trong phiên Code đã thương lượng và còn đủ băng thông, worker thử gửi nền PNG đúng màu cho thay đổi lớn nhưng ít chi tiết. Mỗi lần thử cách nhau ít nhất 600 ms. Cảnh dày vẫn dùng JPEG và gửi lại ảnh rõ khi dừng.

[WebCodecs](https://www.w3.org/TR/webcodecs/) cho phép trình duyệt lựa chọn cách giải mã. Trên Android WebView 110 thử nghiệm, hai khung đầu đều bị giữ dù đã đặt `optimizeForLatency`. Với hai gói đang chờ, bên phát không thể đưa vào khung thứ ba. Khi đã thương lượng chế độ di động và đổi codec tại chỗ, trình xem yêu cầu Code rồi gọi `flush()` một lần trước khi trả lượt gửi. Thời hạn kiểm tra là 110 ms với hai khung và 220 ms với một khung, có thể kéo dài đến 320 ms nếu hàng đợi giải mã vẫn bận. Khi xả thất bại hoặc quá 400 ms, thống kê ghi các khung bỏ qua. Trình xem giữ nguyên phiên cảm ứng và chờ nền mới. Bộ đếm `decoderFallbacks` ghi nhận các lần chuyển kiểu này. [Bài phát lại](../benchmarks/check_remote_mobile_codec.py) đọc dấu nhận dạng trực tiếp từ lớp ảnh đang hiển thị để bắt trường hợp có ACK nhưng thiếu hình.

Có thể tắt riêng các phần tăng tốc ở môi trường tiến trình thử bằng `CHIMERA_PIPEWIRE_NATIVE=0`, `CHIMERA_X264_NATIVE=0`, `CHIMERA_CAPTURE_BANDS=0`, `CHIMERA_MOTION_NATIVE=0`, `CHIMERA_PNG_NATIVE=0` hoặc `CHIMERA_EIS_KEYBOARD=0`. Các biến này lần lượt kiểm soát chụp PipeWire, mã hóa x264 trực tiếp, dải chữ, dò dịch chuyển, tăng tốc PNG và khởi tạo bàn phím EIS. Thử lại với phiên mới. Không có biến nào yêu cầu đổi cấu hình dịch vụ đang chạy.

### Khi băng thông giảm giữa thao tác cuộn

Trên bản thử AB, máy chủ giữ ảnh nền đã kiểm tra đúng từng điểm ảnh khi bộ điều khiển chỉ giảm nhịp hoặc tốc độ truyền xuống mức 1 hay 2. Một thay đổi nhỏ khi đó chỉ cần gửi vùng vừa sửa. Điều kiện gồm cùng kích thước gốc, cùng cấu hình người dùng, không có bộ mã hóa đang hoạt động, không có yêu cầu ảnh mới và không có bản cập nhật dở dang. Giới hạn mỗi gói ở hai mức này bằng `min(65536, max(4096, bitrate_kbps * 150 // fps))` byte, kể cả phần đầu gói và mô tả các vùng. Khi đổi độ phân giải, chuyển Eco, mất ảnh nền, chạm mức giảm 3 hoặc vượt giới hạn, đường xử lý đầy đủ vẫn hoạt động. Đặt `CHIMERA_KEEP_PATCH_BASE=0` để kiểm tra lại hành vi khởi động lại.

[Phát lại trên WSL](reports/remote_recovery_wsl_AB_20261218.json) dùng hình Cairo 1366×768, 12 khung mỗi cảnh, cùng lịch thay đổi mức 0 → 1 → 2 → 1 → 0. Khi giữ nền, 36/36 ảnh PNG và bản cập nhật dựng lại trùng RGB nguồn. Cuộn dọc dùng 121.103 so với 513.446 byte, hai cột dùng 172.340 so với 533.748 byte và lia dùng 168.163 so với 255.815 byte. Đường cũ phát 4 ảnh khóa H.264 mỗi cảnh. Bộ đo chỉ kiểm chứng RGB trên các gói ảnh không mất dữ liệu. Các mức giảm được ép khi lấy mẫu và bên nhận trả ACK ngay sau kiểm tra, nên kết quả cho biết dung lượng và tính đúng đắn của ảnh. Độ trễ mạng phải đo riêng. Chạy `python -m benchmarks.bench_display_recovery --out recovery.json` khi có Pycairo, Pillow, FFmpeg và libx264.

### Chi phí của JPEG và cầu nối WebSocket

Worker Linux có thể dùng libjpeg trực tiếp trên vùng nhớ BGRX đã thuộc về phiên. Mỗi ảnh thử có tối đa 1.400.000 điểm ảnh, chất lượng 35–94 và giới hạn bộ đệm đầu ra 512 KiB. Thiếu thư viện hoặc vượt ngưỡng sẽ dùng lại Pillow. Bản sửa lúc dừng luôn lấy khung mới nhất, kể cả chữ vừa gõ sau ảnh JPEG. Đặt `CHIMERA_JPEG_NATIVE=0` để tắt. Ở [Ubuntu](reports/remote_jpeg_ubuntu_AB_20261218.json) và [WSL](reports/remote_jpeg_wsl_AB_20261218.json), mỗi nơi có 288 cặp trùng từng byte. CPU trung vị cho khâu này giảm 12,3–28,8% trên Ubuntu và 21,3–29,4% trên WSL.

Worker gộp tiền tố 4 byte với bản tin tối đa 16.380 byte. Ở đầu đọc, bản tin trên 8.192 byte được đọc thẳng vào vùng nhớ của khung WebSocket. Cầu nối chỉ phát khi đã nhận đủ dữ liệu. [Bài thử ống truyền và socket cục bộ](reports/remote_bridge_wsl_AB_20261218.json) so sánh cả hai chế độ đệm, 11 kích thước và thứ tự luân phiên. CPU trung vị giảm 3,24–41,69% trên 22 nhóm. Đây là chi phí đường truyền nội bộ của worker, chỉ chiếm một phần tải của toàn phiên.

Trình xem xuất `firstDrawMs` từ lúc yêu cầu phiên, `openToDrawMs` từ lúc kết nối mở và `rttMs` cho vòng ping hợp lệ sau lần vẽ đầu. Echo trong lúc khởi động, trùng, sai thời gian hoặc thuộc phiên trước không cập nhật RTT. Độ trễ lệnh tới ảnh vẫn cần mốc thay đổi hình ở máy phát và đọc lại trên thiết bị nhận.

## Đọc kết quả thử nghiệm mô phỏng ban đầu

Trong [bài đo chuyển động](../benchmarks/bench_remote_video.py), màn hình 1366×768 có chữ màu và nét rộng một pixel. Nguồn thay đổi ở 30 Hz trong 12 giây. Ở chế độ cuộn, tài liệu đi 19 pixel mỗi nhịp. Kéo chéo còn đi ngang 11 pixel. Trong tình huống hai cửa sổ, một nửa đi 19 pixel và nửa kia đi ngược lại 13 pixel. Bộ thử lấy mẫu mới nhất theo thời gian chạy nên từng bên có thể bỏ qua các nhịp khác nhau. So sánh RGB luôn dùng đúng mẫu cuối đã phát của từng bên.

Trong phép đo có băng thông cố định, cả hai cấu hình đều dùng luồng H.264 4:4:4 và cơ chế ACK đã sửa. Cấu hình cố định tắt thích ứng và sao chép vùng. Cấu hình thử bật cả hai. Không dùng số đo của máy chủ cũ làm mốc cố định. Mỗi cặp chạy cố định trước, chế độ thử sau. Các số là quan sát theo từng lượt trên một máy, chưa có khoảng tin cậy.

Độ trễ chuyển động bắt đầu từ nhịp nguồn và dừng khi máy thử nhận ACK sau vẽ, bao gồm thời gian lấy mẫu, mã hóa, tuần tự hóa gói theo tốc độ đã chọn, giải mã và ra lệnh vẽ. Đợi thêm 8 ms trước khi trả chỗ gửi cho bộ điều khiển. Độ trễ này ảnh hưởng khung kế tiếp và không cộng trực tiếp vào mốc ACK đang báo. Bỏ thời gian khởi tạo Chrome và ảnh khóa đầu khỏi khoảng đo chuyển động. Không có mô phỏng mất gói, chuyển tuyến hoặc cạnh tranh băng thông hai chiều. Thông lượng là tải ứng dụng, không gồm tiêu đề IP/TCP. FPS chỉ đếm ACK của ảnh đã vẽ trong giai đoạn chuyển động.

[Bài đo phím](../benchmarks/bench_remote_interaction.py) phát phím vào trang thử Chrome. Desktop mô phỏng chỉ đổi ảnh trong bộ nhớ. Mỗi phím vẽ thêm một mã tám bit phân biệt. Chrome đọc lại tám điểm để kiểm chứng đúng mã rồi ghi mốc thời gian bằng chính đồng hồ của sự kiện bàn phím. Một nửa RTT mô phỏng trên mỗi chiều. Đọc đồng bộ từ canvas có thể tốn thời gian, nhất là lần đầu. Tệp JSON ghi thêm mốc trả về của lệnh vẽ và mốc callback vẽ kế tiếp. Bài này không đo thời gian xử lý phím của hệ điều hành ở xa hoặc ánh sáng phát ra từ màn hình. Các phím cách nhau, không mô phỏng cả đoạn gõ dồn.

P95 là ngưỡng chứa ít nhất 95% mẫu của lượt đó. Ảnh tĩnh được so toàn bộ RGB sau khi trình xem hoàn tất. Giá trị PSNR bằng `null` khi sai số bình phương bằng 0. Khi có đổi độ phân giải, PSNR chuyển động dùng phép nội suy song tuyến tính về kích thước nguồn và không được dùng thay tiêu chí khớp từng điểm. Thời gian phục hồi có tính cả thao tác đọc ảnh trước lúc sửa để đối chiếu, được ghi riêng trong `included_snapshot_ms`.

## Kết quả đo trên bản thử

Các mục phản hồi phím và chuyển động dưới đây ghi lại lượt đầu. Lượt kiểm tra lại dùng mã bàn giao và bổ sung kịch bản gõ khi đang khôi phục chất lượng.

### Phản hồi phím

Có 200 lần gõ đã kiểm đúng mã điểm ảnh, mỗi cấu hình và tốc độ đường truyền có 50 mẫu. Ở 3 Mb/s, trung vị từ phím đến điểm ảnh giảm từ 139,5 xuống 35,5 ms. P95 giảm từ 187,5 xuống 39,7 ms. Nếu chỉ tính tới lệnh vẽ, P95 là 177,2 và 38,0 ms. Kích thước trung bình mỗi cập nhật giảm từ 31.527 xuống 1.504 byte.

Ở 15,8 Mb/s, P95 từ phím đến điểm ảnh giảm từ 80,8 xuống 33,1 ms. Trong lượt ghi nhận cuối, giá trị cao nhất ở chế độ mới là 62,8 ms và 50,9 ms tương ứng với hai đường truyền. Kết quả phím đầu dễ biến động. Ở một lần chạy kiểm tra riêng, lệnh vẽ đầu kết thúc tại 96,4 ms nhưng đọc đồng bộ để xác thực điểm ảnh kết thúc ở 594,5 ms. Do đó không thể dùng một lượt đo ngắn để cam kết độ trễ tối đa.

### Chuyển động

Các số dưới đây đi theo thứ tự cấu hình cố định → chế độ thử. P95 cho biết thời gian nhịp nguồn → ACK ở phía máy thử trong toàn bộ khoảng chuyển động.

- **Cuộn dọc ở 3 Mb/s** đạt 9,5 → 22,9 FPS, P95 235,7 → 129,0 ms, tải ứng dụng 2,88 → 2,49 Mb/s. Chế độ thử dùng 270 lệnh sao chép trong lượt này. Ở 15,8 Mb/s, tốc độ là 24,7 → 24,1 FPS, P95 69,6 → 44,9 ms và tải 7,45 → 2,55 Mb/s.
- **Kéo chéo ở 3 Mb/s** đạt 9,6 → 16,3 FPS, P95 273,3 → 168,5 ms, tải 2,93 → 1,94 Mb/s. Nửa sau đạt P95 80,9 ms. Giá trị cao nhất xấu đi từ 298,5 lên 492,4 ms. Ở 15,8 Mb/s đạt 23,9 → 25,6 FPS, P95 68,0 → 47,6 ms, tải 7,19 → 3,25 Mb/s.
- **Hai cửa sổ cuộn ngược ở 3 Mb/s** đạt 9,5 → 18,9 FPS, P95 239,3 → 93,2 ms, tải 2,89 → 1,87 Mb/s. Ở 15,8 Mb/s, P95 là 76,0 → 69,0 ms, tốc độ giảm từ 22,8 xuống 21,0 FPS và tải giảm từ 6,93 xuống 6,35 Mb/s. Lợi ích khi dư băng thông phụ thuộc nội dung. Trong một lượt trước khi giảm số lần tìm chuyển động không khớp, P95 ở 15,8 Mb/s từng tăng từ 63,2 lên 69,6 ms và giá trị cực đại ở 3 Mb/s từng lên tới 686,3 ms.

Ở 3 Mb/s, kéo chéo và hai cửa sổ hạ từ 1366×768 xuống 1280×720 khi chuyển động. Điểm PSNR khung cuối đang chuyển động giảm từ 16,52 xuống 14,78 dB và từ 19,57 xuống 16,29 dB. Đổi lại, cả sáu lượt thử đều khôi phục đủ 1366×768, khớp mọi byte RGB sau khi dừng. Lần khôi phục cần khoảng 414–416 kB, hoàn tất sau 2,05–2,27 giây ở 3 Mb/s hoặc 1,22–1,57 giây ở 15,8 Mb/s, gồm thời gian lấy ảnh kiểm chứng. Không lượt nào có quá hai gói chờ ACK. Giới hạn sửa tĩnh có thể khiến ảnh nhiều nhiễu không được sửa toàn phần.

### Kiểm tra lại trên mã bàn giao

Lượt thứ hai dùng cùng nội dung, thời lượng và mức băng thông, sau khi sửa lỗi gõ xen vào lúc phục hồi. JSON giữ số liệu gốc ở `motion`, `typing` và số đo lặp ở `repeat`. Hai lượt có một thay đổi mã giữa chúng. Không gộp các P95 thành một phân vị chung. Các phép đo màn hình máy thật và tương thích với `svhome` bên dưới được thực hiện trước phần sửa này.

- **Gõ** được kiểm thêm 200/200 phím theo dấu điểm ảnh. Ở 3 Mb/s, trung vị giảm từ 141,6 xuống 36,1 ms, P95 từ 184,2 xuống 40,3 ms. Ở 15,8 Mb/s, P95 giảm từ 79,6 xuống 32,8 ms. Phím đầu ở chế độ thử có hai đỉnh 337,2 và 430,7 ms. Lệnh vẽ tương ứng đã kết thúc sau 91,8 và 82,4 ms. Phần đọc lại điểm ảnh làm tăng mạnh số đo đầu phiên.
- **Cuộn dọc** ở 3 Mb/s đạt 9,7 → 23,0 FPS, P95 228,7 → 114,0 ms và tải 2,95 → 2,53 Mb/s. Ở 15,8 Mb/s đạt 24,7 → 23,4 FPS, P95 66,8 → 43,2 ms và tải 7,40 → 2,55 Mb/s.
- **Kéo chéo** ở 3 Mb/s đạt 9,8 → 18,2 FPS, P95 259,1 → 99,6 ms và tải 2,97 → 1,82 Mb/s. Đỉnh tăng từ 292,5 lên 351,4 ms. Ở 15,8 Mb/s đạt 24,3 → 25,2 FPS, P95 67,9 → 46,3 ms và tải 7,30 → 3,23 Mb/s.
- **Hai cửa sổ cuộn ngược** ở 3 Mb/s đạt 9,6 → 19,6 FPS, P95 241,2 → 82,4 ms và tải 2,93 → 1,94 Mb/s. Ở 15,8 Mb/s đạt 23,6 → 22,7 FPS, P95 tăng từ 63,1 lên 74,5 ms và tải giảm từ 7,09 xuống 6,87 Mb/s. Đỉnh tăng từ 120,8 lên 315,4 ms. Cả hai lần đo đều ghi nhận FPS thấp hơn cấu hình cố định ở tình huống này. Vì P95 đổi chiều giữa hai lượt, chưa thể kết luận có lợi khi mạng dư băng thông cho loại nội dung này.

Sáu lượt mới ở chế độ thử cũng phục hồi chính xác toàn bộ RGB 1366×768. Thời gian hoàn tất là 2,07–2,14 giây ở 3 Mb/s và 1,18–1,48 giây ở 15,8 Mb/s, tính cả lấy mẫu kiểm tra. Khi kéo chéo hoặc cuộn hai cửa sổ ở 3 Mb/s, video hạ xuống 1280×720 trong lúc chuyển động. PSNR của mẫu chuyển động cuối lần lượt giảm từ 15,25 xuống 14,54 dB và từ 19,47 xuống 15,73 dB.

[Kiểm thử gõ khi đang ghép ảnh](../tests/test_remote_video_browser.py) ép mức điều chỉnh 3, kiểm tra màn hình rộng 640 và 1366 pixel. Trước khi sửa, trường hợp đầu phải ghép lại từ đầu, trường hợp sau quay về video thu nhỏ ngay ở lần gõ đầu tiên. Cả hai đã qua sau khi sửa. Trình duyệt thấy ngay điểm ảnh vừa nhập ở dòng đã nhận và ở dòng chưa nhận, giữ chính xác toàn bộ ảnh sau khi gõ tiếp, rồi quay lại H.264 khi có chuyển động lớn mà không cần khung khóa mới.

### Video khi băng thông thay đổi

[Bộ mô phỏng đường truyền](../benchmarks/remote_variable_link.py) đặt mẫu chuyển động FFmpeg `testsrc2` 960×540 giữa màn hình soạn thảo 1366×768. Mẫu 30 Hz lặp mỗi giây để hai lượt dùng cùng nội dung. Trong mỗi phiên 44 giây, giới hạn tải là 15,8 Mb/s, hạ xuống 3 Mb/s ở giây 6, ngừng chuyển gói từ giây 12 đến 12,45, rồi phục hồi 15,8 Mb/s ở giây 18. ACK được giữ thêm 8 ms. Đây là khoảng dừng truyền có chủ đích. Không chèn mất gói, không đóng WebSocket và không giả lập truyền lại TCP. Không tính ảnh sửa tĩnh cuối phiên trong bài này.

Từ giây 6 đến 12, cấu hình cố định → bản thử đạt 10,0 → 17,2 FPS và P95 233,4 → 174,0 ms. Sau khi thông đường truyền, thời gian chờ một khung **được lấy mẫu sau lúc mở lại** đến khi có ACK là 266,6 → 115,6 ms. Trong cả phiên, P95 giảm từ 216,6 xuống 82,5 ms, đỉnh từ 635,1 xuống 457,0 ms, tải từ 5,56 xuống 4,64 Mb/s. Trung vị tăng từ 50,6 lên 54,6 ms. Cả hai chế độ đều giữ tối đa hai gói chờ.

Theo thời điểm lấy mẫu nguồn, máy gửi hạ từ mức 0 xuống 3 ở giây 6,467, quay lại 2 ở giây 16,667, lên 1 ở giây 22,633 và về 0 ở giây 28,700. Bề rộng đã trở về 1366 pixel từ mức 2. Trong 8 giây cuối, cả hai đạt 22,0 FPS. PSNR của mẫu cuối là 30,72 và 22,66 dB. Quay về cùng mức điều chỉnh chưa bảo đảm cùng chất lượng điểm ảnh. Mỗi cấu hình chỉ được chạy một lần trên chuỗi này. Dữ liệu từng giai đoạn ở `link_change` trong tệp JSON.

### Kiểm tra trên máy thật

Trên Windows 1920×1080, ghép bộ gửi, giao thức WebSocket hiện hành và trang xem Chrome mới. Mỗi cấu hình mở một phiên sạch. Mốc bắt đầu là lúc khởi chạy trình phục vụ sau khi Chrome đã mở, mốc kết thúc là ACK của ảnh hoàn chỉnh đầu tiên. Khi chụp H.264 4:4:4 trong tiến trình thử, thời gian là 786,8 ms và đỉnh bộ nhớ là 103,80 MiB. Khi tách tiến trình, thời gian là 969,0 ms, đỉnh cha 43,04 MiB và đỉnh con 104,67 MiB. Phiên tách này nhận hai khung H.264 và ghép xong 54 dải PNG, trình xem báo PNG 1:1 ở đúng 1920×1080.

Với Code 1:1, mốc trên là 363,3 ms khi chụp trực tiếp và 441,2 ms khi tách. Đỉnh cha lần lượt là 101,54 và 43,44 MiB, đỉnh con đạt 86,09 MiB. H.264 thu nhỏ 960×540 cần 1.090,2 và 1.373,7 ms. Lợi ích tách tiến trình nằm ở bộ nhớ thường trú và khả năng giải phóng tài nguyên sau phiên. Cần kiểm tra lại RSS của daemon trên bản đã tích hợp khi có phép triển khai. Các giá trị trên thuộc bộ thử.

Với `svhome`, trình xem mới nối qua proxy đang chạy đến máy chủ bản cũ, cả hai phiên đều nhận HTTP 101. Chrome vẽ được 4/4 khung H.264 4:4:4 và 1/1 ảnh PNG 1:1 ở 1366×768. Mốc mở kết nối → ACK đầu là 766,7 và 371,5 ms. Không ghi nhận lỗi JavaScript hay giải mã trong mẫu ngắn này. Máy gửi cũ không quảng bá mức điều chỉnh mới. Không gửi thao tác thật để lấy số phản hồi phím trên máy này.

Trình xem cũng qua bài chuyển liên tiếp giữa 720×1280, 3840×2160 và 2560×1080 trong một phiên từ nguồn tổng hợp, có so màu ở góc cuối. Đây là thử nghiệm khả năng đổi kích thước, chưa xác nhận FPS bền vững khi truyền 4K hoặc khi dùng nhiều màn hình cùng lúc.

### Kiểm chứng đợt đầu trước khi thêm đường native Linux

Windows chạy 162 kiểm thử đạt và 11 kiểm thử con đạt trên 12 tệp, gồm 13 ca trình duyệt và 8 ca tính thời gian đường truyền. Bỏ chọn năm ca ngoài phạm vi có thể ghi clipboard, ghi tệp của tính năng Drop, điều khiển tiến trình hoặc chạy intent. Ubuntu WSL chạy 86 kiểm thử đạt trên 6 tệp, gồm chạy worker Linux thực qua stdin/stdout với nguồn thay thế Mutter, mã hóa FFmpeg và kiểm tra ảnh. Một số ca cùng nội dung chạy ở cả hai môi trường. Các ca trình duyệt dùng Chrome riêng và trang xem thật. Thử viewport điện thoại trong Chrome desktop chưa thay thế việc đo trên điện thoại.

```powershell
python -m pytest --tb=short -q tests/test_remote_video.py tests/test_remote_scroll.py tests/test_linux_video_worker.py tests/test_windows_video_worker.py tests/test_remote_video_browser.py tests/test_frame_residency.py tests/test_remote_surface_placement.py tests/test_resident_limits.py tests/test_phantom_wake_proxy.py tests/test_remote_control_suite.py tests/test_clipboard_sync_and_keepalive.py tests/test_remote_video_benchmark.py -k "not test_clipboard_unicode_roundtrip_preserves_original and not test_drop_teleport_roundtrip_and_sanitization and not test_process_stasis_and_kill_guards_plus_live_child and not test_run_intent"
go -C native/chimera_rtc test -count=1 ./...
```

Trên Ubuntu WSL, chạy `python3 -m pytest -p no:cacheprovider -q --tb=short tests/test_remote_video.py tests/test_remote_scroll.py tests/test_linux_video_worker.py tests/test_windows_video_worker.py tests/test_frame_residency.py tests/test_remote_video_benchmark.py` với các thư viện thử nạp từ thư mục cô lập.

Bộ lệnh trên, `ruff check` trên 25 tệp Python và `git diff --check` theo phạm vi thay đổi đều trả mã 0. Đã thử cả các kiểm tra từng bị bỏ qua về cấu hình mặc định và playout WebRTC, sau khi cập nhật kỳ vọng cho đúng cấu hình hiện hành. Không thay đổi mã Go.

Hai wheel đợt đầu còn ở thư mục gốc `dist/remote-video-lab-20261217/` để truy nguyên số liệu cũ. Khi kiểm tra bản mới, đối chiếu thư mục con theo mã cây bằng [báo cáo so sánh](REMOTE_DISPLAY_COMPARISON.md). Cùng phiên bản Python `18.0.0` có nhiều bản dựng, vì vậy cần kiểm tra SHA-256 của tệp thay vì dùng tên wheel để nhận dạng.

Gói Windows x64 mới có `chimera-rtc.exe` và `chimera_nvenc.dll`. Gói Linux x86-64 có `_chimera_pipewire.so` và `_chimera_x264.so` đã liên kết trên Ubuntu đích. Hai nền tảng cùng đóng gói thư viện lõi và số học tương ứng. Xác minh nội dung ZIP, đối chiếu byte 18 mô-đun, nạp từ wheel, tạo trang xem và thử ba đơn vị H.264 trên Linux. Trên bản phân phối khác cần kiểm tra phiên bản libx264 và PipeWire. Nếu thư viện không phù hợp, dùng đường dự phòng hoặc dựng lại từ mã nguồn cho hệ đích.

## Tái hiện

Môi trường đã dùng gồm Windows x64, Python 3.11.7, FFmpeg 9.0.2 từ imageio-ffmpeg 0.8.1, Pillow 10.2.0, Playwright 1.48.0 và Chrome 159.0.8154.59 chạy headless với hồ sơ riêng. Bộ kiểm tra đọc từ máy chủ dùng websockets 16.0. Kiểm tra Linux dùng Ubuntu WSL, Python 3.12.3, FFmpeg 7.0.2, Pillow 12.2.0. Có thể chọn Chrome bằng `CHIMERA_LAB_CHROME`. Thư viện thử nghiệm không được nạp vào daemon khi khởi động.

Các lệnh sau dùng toàn bộ dữ liệu tổng hợp trong bộ nhớ trên loopback. Chạy ở gốc repo, chọn tên tệp JSON chưa có nếu muốn lưu kết quả.

```powershell
python -m pytest -q tests/test_remote_video.py tests/test_remote_scroll.py tests/test_linux_video_worker.py tests/test_windows_video_worker.py tests/test_remote_video_browser.py
python -m benchmarks.bench_remote_video --seconds 12 --mbps 3 15.8 --delay-ms 8 --workload scroll pan split
python -m benchmarks.bench_remote_interaction --count 50 --mbps 3 15.8 --rtt-ms 8
python -m benchmarks.bench_remote_video --variable --workload video --delay-ms 8
python -m benchmarks.bench_remote_canvas --axis effects --rounds 6 --seconds 2 --out effects.json
```

Hai lệnh sau đọc màn hình thật trong phiên đã được phép xem. Lệnh Windows mở socket riêng trong tiến trình thử. Lệnh với peer đi qua proxy cục bộ của dịch vụ đang chạy và chỉ trả ACK của khung hình. Không ghi ảnh xuống đĩa, không đưa thao tác chuột, phím hay clipboard đến máy thật.

```powershell
python -m benchmarks.bench_windows_video --capture-local --mode 444 --host-policy --chrome
python -m benchmarks.check_remote_video --peer svhome --codec both
```

Thay `--mode 444` bằng `--mode tile` hoặc `--mode scaled` để thử hai đường còn lại. Dùng `--host-policy` để đo đúng cấu hình hiện hành hoặc `--isolated` để buộc chụp bằng tiến trình con. Bỏ cả hai cờ để đo chụp trực tiếp trong cùng tiến trình. Cần khởi chạy mỗi phép đo bộ nhớ trong tiến trình sạch. Mốc đỉnh Windows là PeakWorkingSetSize của tiến trình thử, có cả Playwright phía Python khi dùng `--chrome`. Giá trị con là của worker, chưa cộng các tiến trình FFmpeg hay Chrome con cháu. Gói wheel Windows đã kiểm tra có `chimera_nvenc.dll` và `chimera-rtc.exe` trong `chimera_tp/_bin`. Wheel Linux của bản thử chứa `_chimera_pipewire.so` và `_chimera_x264.so` đã biên dịch cho máy đích. Khi tự build ở máy khác, cần thư viện hệ thống tương thích và phải kiểm tra lại nội dung wheel. FFmpeg, Pillow và trình duyệt là điều kiện riêng của các chế độ tương ứng.

## Thử trên Android giả lập

Bài thử dùng Android 15 giả lập, WebView 110.0.5481.154.1, JDK 21.0.11, Android SDK 35 và Build Tools 36.0.0. Dùng máy ảo thử riêng, chọn rõ thiết bị cục bộ bằng `--serial`. Không cần tài khoản, mã ký phát hành hay quyền root. Mỗi APK dùng khóa thử tạm thời. Các lệnh dưới đây dành cho một máy ảo thử sạch và tên đầu ra mới.

```powershell
$serial = 'emulator-5554'
python -B -m benchmarks.build_remote_android --out lab.apk
python -B -m benchmarks.build_remote_android --keyboard --out keyboard.apk
python -B -m benchmarks.build_remote_android --gestures --out gestures.apk
adb -s $serial install lab.apk
adb -s $serial install keyboard.apk
adb -s $serial install gestures.apk
python -B -m benchmarks.bench_remote_android --serial $serial --verify-ime --taps 8 --repeats 4 --out touch.json
python -B -m benchmarks.bench_remote_contacts --serial $serial --out contacts.json
```

Thay giá trị `$serial` bằng thiết bị thử. Có thể bỏ bước tạo, cài bàn phím và cờ `--verify-ime` nếu chỉ đo chạm, cuộn và xoay. Bài thử IME lưu lựa chọn hiện tại, dùng bàn phím ngoại tuyến với nội dung cố định rồi khôi phục thiết lập. Mỗi kết nối dùng một cổng chuyển tiếp tạm, vé riêng và một máy nhận trên loopback. Mã kiểm tra so lệnh nhận được với các gói đã gửi và xác nhận màu của ảnh phản hồi cuối. Không chuyển chuột hoặc phím đến màn hình làm việc.

Gói đa điểm phát các [MotionEvent của Android](https://developer.android.com/reference/android/view/MotionEvent) ngay trong WebView thử, đổi chỉ số ngón sau mỗi lần nhấc theo [quy tắc đa điểm](https://developer.android.com/develop/ui/views/touch-and-input/gestures/multi). Nó kiểm tra cuộn hai và ba ngón, hủy giữa chừng, phóng, dịch bằng ngón còn lại, thu lại và kéo thả ở hai chiều màn hình. Dữ liệu từ thiết bị giả lập không đo độ nhạy cảm biến, tốc độ quét vật lý hay mạng di động.

## Đóng FFmpeg khi đổi cấu hình

Với bộ mã hóa nhận ảnh thô, luồng ghi đóng đầu vào để FFmpeg tự kết thúc. Trên Windows, khi đã lấy được trọn khung cuối, tiến trình được tối đa một giây để thoát. Nếu lần ghi tiếp theo bị kẹt, chưa có hình hoặc nhận EOF sớm, giới hạn vẫn là 250 ms. Trên Linux giới hạn luôn là 250 ms. Chỉ tiến trình con của phiên đó mới bị dừng cưỡng bức khi hết thời gian. Kiểm tra trong `tests/test_remote_video.py` gồm cả trường hợp một khung đã thành công rồi khung kế tiếp hết thời gian.

## Kiểm tra trước và sau khi chuyển phiên bản

Dùng hai đầu đã cập nhật trong môi trường thử, cùng màn hình và cùng nội dung. Đo riêng lúc mở desktop, gõ chữ có dấu, cuộn tài liệu, kéo cửa sổ, xem video và đổi màn hình. Kiểm tra khi tab bị ẩn, khi mất mạng rồi kết nối lại, khi ép 4G và khi bộ mã hóa rời phiên. Ghi P50, P95, P99, cực đại, thông lượng, số khung mất, thời gian hồi phục, CPU và bộ nhớ cả hai đầu. Không suy ra độ trễ vật lý từ ACK. Muốn kết luận phím → hiển thị trên thiết bị thật cần dấu hiệu nhìn thấy tương ứng với từng thao tác ở phía máy được điều khiển và phương pháp đo quét màn hình độc lập.

Tuân theo [quy tắc nghiệm thu](UNIFICATION_DOCTRINE.md) của repo. Giữ daemon dưới 80 MiB, không thăng hạng nếu P99 hoặc tải máy khác xấu đi khi đo thật. Chỉ chuyển từ Lab qua Shadow rồi Active bằng quy trình đã được cho phép. Nếu dữ liệu xấu đi, quay về ưu tiên cũ và tắt lựa chọn thử nghiệm trước khi đo lại. Phạm vi đo chưa bao gồm chạy dài ngày trên WAN có mất gói, cảm biến điện thoại thật, màn hình bảo mật thật hoặc so sánh đầy đủ mọi cấu hình của RDP và TeamViewer. Xem trạng thái từng máy trong [hướng dẫn kiểm tra Live](REMOTE_WEB_CHECK.md).
