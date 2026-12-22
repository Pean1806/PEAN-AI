# PEAN AI

Dashboard local để ghi nhận dữ liệu TikTok công khai qua nguồn chính thức và dữ liệu Analytics do chủ kênh xuất từ TikTok Studio. Ứng dụng không đăng, sửa hoặc xóa nội dung.

## Kiến trúc giai đoạn đầu

```text
Trình duyệt trên MacBook
        │
        ▼
Streamlit (app.py) ── TikTok oEmbed (từng URL video do người dùng nhập)
        │
        ├── CSV do người dùng xuất từ TikTok Studio
        ▼
SQLite cục bộ (data/pean_ai.sqlite3)
        ├── snapshots: hiệu suất theo video
        └── daily_channel_stats: Overview.csv theo ngày, tách khỏi video
```

- **Giao diện:** Streamlit, Python; chạy cục bộ, không cần dịch vụ trả phí.
- **Nguồn công khai hiện có:** endpoint oEmbed chính thức cho từng URL video do người dùng nhập. Đây là thông tin nhúng cơ bản, không phải API analytics; không tự khám phá danh sách video, lượt xem hay ngày đăng.
- **Nguồn công khai có thể mở rộng:** TikTok Display API có endpoint list video và trả metadata như mô tả, thời gian đăng cùng một số số đếm. Cần TikTok Developer account, Login Kit/TikTok API product được duyệt, scope `video.list` và người dùng OAuth cho ứng dụng. Chưa bật vì cần đăng ký/duyệt và xử lý token OAuth an toàn. [Tài liệu Display API](https://developers.tiktok.com/docs/en/display-api-overview) · [Điều kiện](https://developers.tiktok.com/docs/en/display-api-get-started)
- **TikTok Studio:** người dùng tải CSV sau khi tự đăng nhập; PEAN AI chỉ đọc tệp được chọn. Không có cookie, mật khẩu hoặc tự động hóa phiên đăng nhập.
- **Overview.csv:** lưu số liệu toàn kênh riêng vào `daily_channel_stats`, cập nhật/upsert theo ngày và vẽ biểu đồ lượt xem video, lượt xem hồ sơ, lượt thích, bình luận, chia sẻ.
- **Lưu trữ:** SQLite trong `data/`; mỗi lần oEmbed thêm bản ghi lịch sử `public_observations`; mỗi dòng Studio thêm snapshot, không cập nhật đè snapshot cũ.
- **Phân tích:** chênh lệch follower giữa snapshots và so sánh lượt xem trên/dưới trung vị giữa những video có snapshot. Đây là đánh giá tương đối; snapshot ở thời điểm khác nhau hạn chế khả năng so sánh.
- **Phân tích nội dung sâu:** ghép MP4/transcript với số liệu SQLite. URL TikTok chỉ là liên kết tham chiếu; kết quả phân tích giữ trong phiên Streamlit, không ghi vào SQLite.

## Chạy trên MacBook

Mở Terminal tại thư mục dự án và chạy:

```bash
cd "/Users/trangntt/Documents/Documents/WorkPlace/PEAN-AI"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
streamlit run app.py
```

Dashboard mở trong trình duyệt tại địa chỉ local Streamlit in ra. Dữ liệu SQLite được tạo tự động khi mở ứng dụng. Để dừng, quay lại Terminal và nhấn `Control-C`.

## Thu thập video công khai

Nút **Mở hồ sơ TikTok @peannhatchu** mở trang để bạn tự xem bằng trình duyệt. Mở tab **Video công khai**, dán URL video công khai rồi chọn **Lấy thông tin công khai**. Không có cơ chế tự tìm toàn bộ video của tài khoản. Mỗi lần gọi được lưu thành một observation lịch sử; bảng video hiện thông tin mới nhất. oEmbed thường chỉ trả thông tin nhúng cơ bản và không được dùng làm Analytics.

## Nhập TikTok Studio

Sau khi tự đăng nhập TikTok Studio và xuất báo cáo, chọn CSV trong tab **TikTok Studio**. Hỗ trợ Content.csv với `Video link`, `Post time`, các cột `Total ...`, `Video title`, cùng CSV chuẩn hóa cũ với các cột:

| Cột | Bắt buộc | Nội dung |
| --- | --- | --- |
| `video_url` | Có | URL video tương ứng; dòng follower tổng có thể dùng URL kênh làm mã tham chiếu |
| `collected_at` | Có | Thời điểm snapshot, nên dùng `YYYY-MM-DD` |
| `views` | Không | Lượt xem |
| `likes` | Không | Lượt thích |
| `comments` | Không | Bình luận |
| `shares` | Không | Chia sẻ |
| `followers` | Không | Số follower ghi nhận tại thời điểm snapshot |

Nếu CSV Studio thực tế dùng tên cột khác, cần bổ sung bộ ánh xạ theo mẫu xuất của tài khoản trước khi nhập; dashboard không tự đoán tên cột để tránh gán sai dữ liệu. Trường rỗng/không hợp lệ được lưu là `NULL`, không chuyển thành 0.

### Overview.csv

Tab TikTok Studio cũng nhận `Overview.csv` với các cột `Date`, `Video Views`, `Profile Views`, `Likes`, `Comments`, `Shares` (không phân biệt hoa thường). Dữ liệu được lưu riêng trong bảng `daily_channel_stats`; nhập lại cùng ngày sẽ cập nhật hàng đó thay vì tạo bản ghi trùng. Các ngày khác đã lưu được giữ nguyên.

Export hiện tại có `Date` dạng tháng-ngày không kèm năm. PEAN AI giữ nguyên nhãn và dùng khóa ngày tháng `--MM-DD`, không tự suy ra năm. Vì vậy nếu nhập dữ liệu nhiều năm, cùng một tháng-ngày sẽ cập nhật cùng một hàng; cần export có năm để phân biệt ngày xuyên nhiều năm.

### Phân tích nội dung video

Trong tab **Phân tích nội dung**, chọn video đã nhập (hoặc nhập URL), rồi tải MP4 hoặc dán transcript. URL một mình không đủ để phân tích. MP4 được giải mã cục bộ thành khung hình mẫu và âm thanh; sau khi người dùng xác nhận, khung hình/transcript được gửi đến OpenAI API. Nếu chỉ nhập transcript, transcript được gửi để phân tích hook, chủ đề, thông điệp, cảm xúc, cấu trúc và CTA. Cần OpenAI API key; hiện không có backend AI phân tích cục bộ.

Nhập key trong dashboard và tích checkbox đồng ý trước khi bấm phân tích. PEAN AI không ghi key, MP4, transcript hoặc kết quả phân tích vào SQLite; kết quả chỉ sống trong phiên hiện tại. API có thể phát sinh phí theo model/token; xem [bảng giá API](https://developers.openai.com/api/docs/pricing). MP4 chỉ gửi ảnh khung hình để phân tích thị giác; âm thanh được tách tạm trên máy rồi gửi riêng để phiên âm. Nếu transcript không có timestamp, hook 3 giây đầu được ghi là ước lượng từ phần mở đầu, không khẳng định thời điểm chính xác.

## Cấu trúc

```text
PEAN-AI/
├── app.py                 # Dashboard, nguồn oEmbed, nhập CSV và báo cáo
├── requirements.txt       # Phụ thuộc Python
├── README.md              # Hướng dẫn sử dụng
├── .gitignore
└── data/                   # SQLite tự tạo khi chạy (được Git bỏ qua)
```

## Giới hạn hiện tại

- Chưa kết nối API analytics được TikTok cấp quyền riêng cho ứng dụng.
- Việc lấy oEmbed theo từng URL không tự khám phá danh sách video của kênh.
- Mẫu CSV là hợp đồng nhập liệu ban đầu; định dạng export thật cần được đối chiếu trước khi đưa vào sử dụng thường xuyên.
- Chưa có dữ liệu lịch sử nên tăng trưởng follower chưa thể tính. Hãy lưu snapshot định kỳ để có thể so sánh.
- Không tự động hóa trình duyệt để trích xuất hồ sơ/Studio. Terms của TikTok hiện nêu hạn chế scrape/crawl/export/extract bằng hệ thống tự động nếu không được chấp thuận bằng văn bản. Hãy xác minh điều khoản áp dụng cho khu vực/tài khoản của bạn trước khi tích hợp. [TikTok Terms](https://t.tiktok.com/legal/page/us/terms-of-service/en?lang=en)

## Khả năng tự động hóa và xác nhận cần thiết

| Chức năng | Trạng thái | Cần người dùng |
| --- | --- | --- |
| Mở hồ sơ công khai | Đã có; chỉ mở liên kết trong trình duyệt | Người dùng tự xem |
| Lấy metadata bằng oEmbed | Đã có; theo URL video do người dùng nhập | Nhập URL và bấm lấy |
| Tự quét danh sách video trên trang profile | Không triển khai; trang web scrape không phải đường truy cập đã được xác nhận | Cần API chính thức/phê duyệt nếu muốn tự động |
| TikTok Display API | Có thể làm sau khi TikTok duyệt app/scope | Tạo developer app, hoàn tất OAuth và cấp quyền |
| TikTok Studio Analytics | Nhập CSV thủ công hiện có | Người dùng tự đăng nhập, xuất báo cáo và tải CSV |
| Đọc Studio qua Playwright/bot | Không triển khai do rủi ro vi phạm điều khoản và xử lý phiên đăng nhập | Cần TikTok cho phép bằng văn bản/API chính thức |
| Lịch chạy | Chưa cấu hình | Chỉ nên bật cho nguồn API được duyệt; hiện cập nhật thủ công |

## Chi phí đề xuất

Chi phí giai đoạn local bằng 0 ngoài máy tính và kết nối Internet: Python, Streamlit và SQLite miễn phí. Display API không có phí công khai trong tài liệu đã xem, nhưng cần developer account/app review và không đảm bảo được duyệt. Không cần dịch vụ scraping bên thứ ba hay hosting để chạy trên MacBook.
