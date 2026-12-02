# MLBB Meta Lab

Pipeline PostgreSQL cho dữ liệu xếp hạng Mobile Legends: Bang Bang. Rone Arena
cung cấp win, pick và ban rate cho sáu bậc rank, với cửa sổ 1 và 7 ngày.
MLBBDex cung cấp tên, role, lane và ngày ra mắt nếu nguồn ghi đủ ngày, tháng, năm.

## Chạy local

Cần Python 3.11+, [uv](https://docs.astral.sh/uv/) và PostgreSQL 16. Có thể
dùng PostgreSQL sẵn có qua `DATABASE_URL` hoặc khởi động database local bằng
Docker Compose. Tạo database rỗng cho pipeline.

```sh
uv sync --locked
cp .env.example .env
docker compose up -d --wait db
uv run --locked alembic upgrade head
```

Điền email liên hệ thật trong `USER_AGENT` trước khi gọi API. Kiểm tra
`DATABASE_URL` trong `.env` nếu dùng database khác cấu hình Compose.

```sh
uv run --locked mlbb daily
```

Lệnh `daily` nạp danh mục hero, lưu snapshot hero stats, đồng bộ lịch patch
và patch notes, sau đó gắn patch cho snapshot, kiểm tra chất lượng và tính M1. Snapshot được gán ngày bắt đầu
lượt thu thập theo giờ Việt Nam. Có thể chạy từng bước:

```sh
uv run --locked mlbb collect heroes
uv run --locked mlbb transform heroes
uv run --locked mlbb collect hero_stats
uv run --locked mlbb collect patches
uv run --locked mlbb transform patches
uv run --locked mlbb transform hero_stats
uv run --locked mlbb check
uv run --locked mlbb run m1
```

Dùng `--date YYYY-MM-DD` với `transform hero_stats`, `check` và `run m1`.
Để tái xử lý một khoảng ngày đã thu thập, chạy lệnh bên dưới với ngày tương
ứng. Khoảng ngày bao gồm cả hai đầu. Pipeline báo lỗi ở ngày thiếu dữ liệu raw.

```sh
uv run --locked mlbb backfill --job transform.hero_stats --from 2026-12-03 --to 2026-12-10
```

## Warehouse và M1

- `raw` lưu body, SHA-256, URL và nhật ký lượt chạy. Một payload giống hệt có
  thể xuất hiện trong nhiều lượt chạy mà chỉ chiếm một bản lưu.
- `core` dùng lượt thu thập hoàn chỉnh gần nhất của ngày. Tên hero được đối
  chiếu với danh mục MLBBDex. Tỷ lệ sai, hero lạ hoặc bản ghi trùng làm dừng
  transform. Các ngưỡng cảnh báo mềm được áp dụng trong `mlbb check` và kết quả
  ghi vào `core.hero_stats_quality`. Tổng pick rate của Rone Arena xấp xỉ
  100% vì nguồn biểu diễn tỷ trọng trên tổng lượt chọn.
- `core.v_patch_calendar` gắn patch Original Server nếu đã nạp lịch vào
  `core.patches`. Khi lịch trống, `patch_id` để trống.
- `analytics.hero_wr_shrunk` lưu posterior mean và khoảng khả tín 95% cho
  `K = 100000, 1000000, 10000000`. M1 fit Beta prior theo role đầu tiên
  trong danh mục, riêng theo ngày, rank và cửa sổ. Nhóm chỉ có một hero dùng
  prior chung của lát dữ liệu đó. Nếu cả lát chỉ có một hero thì dùng
  Beta(10, 10). `n_eff = pick_rate / 100 × K` là xấp xỉ theo tỷ trọng lượt
  chọn của nguồn. Đánh giá MSE với dữ liệu sau 7 ngày cần lịch sử snapshot.

## Test và lint

```sh
uv run --locked ruff check .
uv run --locked mypy
uv run --locked pytest -q
```

Test tích hợp dùng một database riêng và chạy Alembic upgrade/downgrade.
Tạo database test rỗng để chạy toàn bộ suite:

```sh
docker compose exec -T db createdb -U mlbb mlbb_test
TEST_DATABASE_URL=postgresql+psycopg://mlbb:mlbb@localhost:5432/mlbb_test \
  uv run --locked pytest -q
```

## GitHub Actions

CI chạy lint, mypy, unit test và test tích hợp với PostgreSQL 16. Workflow
`daily_stats.yml` chạy `mlbb daily` và job chỉ chạy khi repository variable
`DAILY_STATS_ENABLED` bằng `true`.

Khi đã sẵn sàng, migrate database mà GitHub Actions có thể kết nối, cấu hình
secrets `DATABASE_URL` và `USER_AGENT`, rồi đặt `DAILY_STATS_ENABLED=true`.
Chạy thủ công một lượt để kiểm tra trước khi bỏ comment phần `schedule`
(`30 11 * * *`, 18:30 giờ Việt Nam).

## Nguồn

- Thống kê xếp hạng qua API cộng đồng. [Rone Arena](https://arena.rone.dev/docs/heroes/heroes/rank)
- Danh mục hero qua MLBBDex, ghi công Mobile Legends Wiki (CC BY-SA) theo metadata nguồn.
  [MLBBDex Public API](https://mlbbdex.com/en/api-doc) · [Mobile Legends Wiki](https://mobilelegends.fandom.com/)

## Dashboard Streamlit

Sau khi chạy `mlbb daily`, mở dashboard từ thư mục gốc:

```sh
uv sync --locked --extra dashboard
uv run --locked --extra dashboard streamlit run dashboard/app.py --server.address 127.0.0.1
```

Nếu đã cài gói dashboard vào `.venv`, có thể chạy trực tiếp
`./.venv/bin/streamlit run dashboard/app.py --server.address 127.0.0.1`.

Mở [localhost:8501](http://localhost:8501). Dashboard lấy cấu hình từ
`.env` và truy vấn PostgreSQL ở chế độ chỉ đọc. **Meta Overview** có bộ
lọc ngày, rank, cửa sổ, role, lane và tên hero, cùng xu hướng win rate
30 ngày. **Hidden OP** so sánh win rate gốc và hiệu chỉnh, có biểu đồ
điểm OP theo ban rate và nút chuyển giữa ba mức K.

### Hero Finder và Ops

**Hero Finder** gợi ý tối đa năm hero cùng lane dựa trên 1–5 hero yêu thích,
role, lane, điểm thuộc tính và specialty hiện có trong MLBBDex. Điểm meta
dùng M1 ở K = 1.000.000. Dữ liệu thiếu được tính trung tính. Có thể chạy
từ CLI với `mlbb run m6 --favs xavier --lane mid`.

**Ops** hiển thị 30 lượt thu thập gần nhất, cảnh báo dữ liệu và lịch patch.
**Hidden OP** tính MSE cho từng K khi có snapshot đúng sau 7 ngày, với
thống kê riêng cho các hero có tỷ trọng pick không quá 0,5%.

### Đồng bộ lịch patch

`mlbb daily` tự đồng bộ patch trước khi gắn patch cho snapshot. Nếu đồng bộ
thất bại, pipeline giữ snapshot đã thu thập, hoàn tất hero stats và M1 bằng
lịch patch đã lưu, rồi báo lỗi để có thể chạy lại.

Có thể chạy riêng sau khi đã nạp danh mục hero:

```sh
uv run --locked mlbb collect patches
uv run --locked mlbb transform patches
uv run --locked mlbb transform hero_stats --date 2026-12-02
```

Dùng ngày cần gắn lại patch ở lệnh cuối. Lịch lấy các mục có ngày phát hành
từ MLBBDex. Bước thu thập lấy thêm chi tiết ba patch Original Server gần
nhất và lưu điều chỉnh hero có nội dung, nhãn và slug khớp danh mục.
Hồ sơ Hero Finder dùng thuộc tính hiện tại của MLBBDex. Các tính năng như
dash, miễn khống chế và tag chiến thuật chi tiết cần dữ liệu bổ sung.

### Phần roadmap còn lại

- M2 phân tích thay đổi hero. Phần tác động theo mức sử dụng item cần dữ liệu build.
- M3 cần dữ liệu nhiều patch và đặc trưng pro để đánh giá theo thời gian.
- M4 cần lịch sử draft pro. M5 cần dữ liệu item/build và cách định giá stat.
- M1 cần thêm snapshot để đo MSE thực tế theo cửa sổ 7 ngày.


### M2 Patch Impact

Sau khi nạp patch notes và chạy migration, mở
[Patch Impact](http://127.0.0.1:8501/patch-impact). Chọn patch, hero, rank và
chỉ số. Dashboard tính từ warehouse ở chế độ chỉ đọc. CLI lưu kết quả vào
`analytics.patch_effects` và có thể chạy lại cho cùng lựa chọn:

```sh
uv run --locked alembic upgrade head
uv run --locked mlbb run m2 --patch 2.2.23 --hero xavier --rank glory --metric win_rate
```

- Mặc định dùng rate cửa sổ 1 ngày. M2 yêu cầu đủ ngày −7 đến −1 và +2 đến
  +14, bỏ ngày phát hành và ngày kế tiếp. Cửa sổ có thêm patch Original Server
  được đánh dấu và dừng ước lượng.
- ITS hồi quy phân đoạn, với sai số chuẩn Newey–West theo lag lịch tối đa ba
  ngày. Hệ số mức tại ngày 0 được ngoại suy từ hai đoạn.
- DiD so sánh với trung bình nhóm ít nhất ba hero cùng role có đủ ngày và
  không có điều chỉnh đã ghi nhận. Hệ số DiD là thay đổi trung bình của chênh
  lệch trước/sau. Event study dùng ngày −1 làm mốc và hiển thị dải placebo từ
  việc lần lượt xem một hero đối chứng là hero được thay đổi. Dải này là mốc
  so sánh thực nghiệm. Khoảng tin cậy 95% của hệ số DiD dùng Newey–West.
- Một ước lượng ứng với một hero trong một patch. Cần xem xu hướng trước patch,
  độ đầy đủ của patch notes và các yếu tố cùng thời điểm khi diễn giải.
  Cửa sổ rate 7 ngày có thể trộn trận trước và sau patch.
