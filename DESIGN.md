# Pickleball Monitor — Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                          YOUR DEVICES                               │
│                                                                     │
│  Browser ──────────────────────────────────┐                        │
│  Telegram app ─────────────────────────────┼──► (internet)          │
└────────────────────────────────────────────┼────────────────────────┘
                                             │
              ┌──────────────────────────────┼──────────────────────────┐
              │  AWS region                  │                          │
              │                             ▼                           │
              │  S3: <ui-bucket>/index.html                             │
              │        (serves static UI)    │                          │
              │                             │ API calls (Basic Auth)    │
              │                             ▼                           │
              │  ┌──────────────────────────────────────────────┐      │
              │  │   Lambda: <function-name>                     │      │
              │  │   (Docker / ECR, Python 3.12 + Playwright)   │      │
              │  │                                               │      │
              │  │  Entrypoints:                                 │      │
              │  │   • Function URL  ◄── Browser / Telegram      │      │
              │  │   • EventBridge   ◄── cron every 15 min       │      │
              │  │   • SQS trigger   ◄── delayed self-queued work│      │
              │  │                                               │      │
              │  │  Routes handled:                              │      │
              │  │   GET  /state          GET  /scan             │      │
              │  │   PUT  /watch          POST /force-scan        │      │
              │  │   PUT  /auto-book      PUT  /scan-interval     │      │
              │  │   GET  /my-reservations                        │      │
              │  │   PUT  /my-reservations (manual refresh)       │      │
              │  │   PUT  /focus-newest-weekend                   │      │
              │  │   POST /telegram  (Telegram webhook)           │      │
              │  └──────────┬────────────────────────────────────┘      │
              │             │                                            │
              │    ┌────────┼────────────────────────────────┐          │
              │    │        │  Lambda talks to:               │          │
              │    │        ▼                                 │          │
              │    │  S3 (state.json, bot chat history,       │          │
              │    │      telegram_usage.json, scan history)  │          │
              │    │        │                                 │          │
              │    │        ▼                                 │          │
              │    │  SQS: <work-queue-name>                   │          │
              │    │  (schedules delayed probes, up to 15min) │          │
              │    │        │                                 │          │
              │    │        ▼                                 │          │
              │    │  SNS → SMS  ─┐                           │          │
              │    │  SES → Email ┼─ all fire together on     │          │
              │    │  Telegram   ─┘   every notify() call     │          │
              │    └─────────────────────────────────────────┘          │
              └──────────────────────────────────────────────────────────┘
                             │
              ┌──────────────┼──────────────────────────────────────────┐
              │  External    │                                           │
              │              ▼                                           │
              │  rec.us API (api.rec.us/v1/...)                         │
              │   • Firebase REST auth  (token, ~0.4s)                  │
              │   • Availability scan   (3 courts × 1 req, parallel)    │
              │   • Booking + credit checkout  (on open auto-book slot) │
              │   • My reservations sync                                 │
              │                                                          │
              │  Playwright/Chromium  (only for booking confirmation UI) │
              │                                                          │
              │  Telegram Bot API                                        │
              │   • Outbound: slot alerts, booking results               │
              │   • Inbound:  /telegram webhook → Claude API →           │
              │               tool calls (add/remove watches, scan, etc) │
              │                                                          │
              │  Anthropic Claude API  (Telegram bot reasoning)          │
              └──────────────────────────────────────────────────────────┘
```

## Key flows

**Scheduled scanning:** EventBridge fires every 15 min → Lambda checks if a real scan is due
(based on `scan_interval_hours`) → runs scan → queues an SQS follow-up probe for sub-15-min
precision around slot-release times (weekend burst). SQS → Lambda handles delayed probes
without sleeping inside a running invocation.

**Booking:** scan finds an `auto_book` slot open → Playwright starts → Firebase REST auth →
booking API POST → up to 5 retries → `notify()` fires SMS + email + Telegram with result.

Checkout applies organization credit first. If a balance remains, the booking client looks up the participant's saved payment methods and selects the first active, unexpired, non-transient Stripe card in rec.us response order. It sends the rec.us card ID as `paymentMethodId` for the remaining amount and uses the same card's Stripe `referenceId` if the payment intent needs confirmation. Without an eligible card, it records an error and skips the payment request. Free and fully credit-funded bookings skip card lookup.

结账时优先使用场馆余额。如果仍需付款，预订客户端会按 rec.us 返回的顺序，选择参与者账户中第一张未归档、未过期且非临时的 Stripe 卡。支付剩余金额时，客户端将该卡的 rec.us ID 作为 `paymentMethodId` 提交。如需确认付款意图，则使用同一张卡的 Stripe `referenceId`。若无可用卡，客户端记录错误并跳过付款请求。免费或余额足够时不查询银行卡。

When an organization-credit payment returns HTTP 200 with status `pending`, the booking path pauses reservation retries and polls the specific booking ID six times, one second apart, using a short timeout for each request. A confirmed, non-canceled booking is treated as success even if the payment record is still pending; retries resume only when no valid booking appears after the bounded attempts.

当 organization-credit 付款返回 HTTP 200 且状态为 `pending` 时，预订流程会暂停重复提交 reservation，以一秒间隔轮询对应的 booking ID 六次，并为每次请求设置较短的超时。只要 booking 已确认且未取消，即使 payment 记录仍是 pending，也会判定预订成功；只有在限定次数内没有出现有效 booking 时，才会恢复重试。

**Telegram bot:** inbound message → `/telegram` webhook → Lambda passes conversation to
Claude API with tool definitions → Claude calls tools (add/remove watches, trigger scan,
check state) → Lambda executes tools → reply sent back via Telegram Bot API.

**Notifications:** `notify()` attempts SMS (SNS), email (SES), and Telegram independently
in sequence; each failure is logged and swallowed so the others still fire.

## ECR retention preview / ECR 镜像保留预览

After deployment, `deploy.sh` runs `python3 scripts/ecr_retention.py` locally. It reads ECR metadata and index manifests in us-west-2, checks the current Lambda image, and prints CSV to stdout. The summary goes to stderr. A preview failure logs a warning after deployment. There is no new cloud job or permission. The preview downloads no image layers and sorts N digests in O(N log N) time.

部署完成后，`deploy.sh` 在本机运行 `python3 scripts/ecr_retention.py`，读取 us-west-2 的 ECR 元数据和索引清单，核对当前 Lambda 镜像，将 CSV 输出到标准输出，摘要输出到标准错误。预览失败时会在部署后记录警告。无需新增云任务或权限。预览不下载镜像层，对 N 个摘要排序的时间复杂度为 O(N log N)。

Keep the three latest top-level images by push time and the last push from each of the three preceding completed Pacific calendar quarters. Overlaps count once and empty quarters stay empty. Always retain the current Lambda digest and dependencies of retained indexes. REVIEW entries require separate approval and a check of published versions before deletion. The script never deletes or retags images.

按推送时间保留最新的三个顶层镜像，以及太平洋时间之前三个完整自然季度各自最后推送的镜像。重叠项只计一次，空季度不补位。始终保留当前 Lambda 的镜像及保留索引引用的依赖。删除 REVIEW 项之前须另行获得批准并检查已发布的版本。脚本不会删除镜像或修改标签。

## Microlog telemetry

Scheduled Lambda invocations send one sanitized outcome event directly to the Microlog
REST API. The integration covers targeted daily scans, forced full-refresh workers,
booking-agent phases, and EventBridge scheduled ticks. HTTP requests and SQS probe items
are not logged to Microlog, which prevents request traffic and release bursts from creating
high-volume telemetry.

计划中的 Lambda 调用会直接向 Microlog REST API 发送一条脱敏后的结果事件。接入范围包括每日定向扫描、强制完整刷新 worker、booking-agent 阶段以及 EventBridge 定时 tick。HTTP 请求和 SQS probe 项不会写入 Microlog，避免请求流量和抢票 burst 产生大量遥测。

Each event contains only the event name, duration, optional booking-agent phase, and error
class. It never includes account emails, credentials, reservation dates or times, courts,
payment identifiers, booking identifiers, exception messages, or response bodies.

每条事件只包含事件名称、耗时、可选的 booking-agent 阶段以及异常类型。绝不包含账号邮箱、凭据、预订日期或时间、球场、付款标识、预订标识、异常原文或响应正文。

`microlog_client.py` performs one synchronous `POST /logs/write` with a five-second timeout
and no retry. A telemetry failure is written to local stderr and never changes the Lambda
result. A primary Lambda failure is reported by exception class and then re-raised.

`microlog_client.py` 会同步执行一次 `POST /logs/write`，超时五秒且不重试。遥测失败会写入本地 stderr，但不会改变 Lambda 的运行结果。Lambda 主任务失败时，只上报异常类型，然后重新抛出原异常。

Deployment loads the gydd.com Microlog credential from
`~/.config/kma/microlog.env`, then allows the ignored project `.env` to override it. The
deployment script copies Microlog settings into the existing Lambda environment; no IAM
permission is widened. This does widen the secret's exposure to the Pickleball Lambda
runtime and sends sanitized operational metadata to Microlog.

部署时先从 `~/.config/kma/microlog.env` 加载 gydd.com Microlog 凭据，再允许被忽略的项目 `.env` 覆盖。部署脚本会把 Microlog 配置写入现有 Lambda 环境变量；不会扩大 IAM 权限。这会把密钥的可见范围扩大到 Pickleball Lambda 运行环境，并将脱敏后的运行元数据发送到 Microlog。

The repeated work is one sub-1-KB HTTPS request per selected invocation. Time and data
growth are `O(1)` per run, with no rereading or uploading of historical logs. Expected
volume is under roughly 120 writes per month with the current schedules. No new AWS
resource or fixed monthly AWS cost is introduced; variable Microlog storage/API cost
depends on the gydd.com account plan and must be checked after deployment.

重复工作是每个选定调用发送一次小于 1 KB 的 HTTPS 请求。每次运行的时间和数据增长均为 `O(1)`，不会重新读取或上传历史日志。按当前计划，预计每月少于约 120 次写入。不会新增 AWS 资源或固定月费；Microlog 的可变存储/API 成本取决于 gydd.com 账户套餐，部署后必须核对实际费用。

## Booking screenshots

Receipt screenshots of rec.us booking pages are captured by the `booking_screenshots` queue job, not at booking time. The 15-minute EventBridge tick (`pickleball-hourly-scan`) calls `_queue_booking_screenshots_if_due` first thing. From 10 PM Pacific (`_SCREENSHOT_HOUR_PT`) it queues the job once per Pacific day, writing `screenshots_queued_on` to state before the send (and clearing it if the send fails, since the worker and the daily scan rewrite whole state), so duplicate ticks do nothing and a failed enqueue is retried on the next tick until midnight. It is independent of the scan interval and handles DST because it uses Pacific time. If the enqueue fails, Telegram is alerted on the first tick of each hour from 10 PM until it succeeds. At 8 AM Pacific a heartbeat check alerts if `last_screenshot_run` is more than 30 hours old. The work queue has no dead-letter queue (adding one needs SQS permissions the deployer role lacks). Each job run is incremental: it only visits upcoming bookings that still have no stored JPEG, soonest first, captures at most 6, and stops starting new captures after 600 seconds (the work queue visibility timeout is 1200 seconds, above the 900-second Lambda timeout). A Telegram alert lists failed bookings whose date is within 3 days (`_ALERT_WITHIN_DAYS`); a fully successful run is silent. Every run writes `last_screenshot_run` (`at`, `needed`, `captured`, `failed`) to state so a silent success can be told apart from a run that never happened. A booking that keeps failing is retried every night until its date passes, and alerts only once it is within 3 days of that date.

收据截图由 `booking_screenshots` 队列任务拍摄，而不是在订场时。每 15 分钟一次的 EventBridge tick（`pickleball-hourly-scan`）一开始就调用 `_queue_booking_screenshots_if_due`。从太平洋时间晚上 10 点（`_SCREENSHOT_HOUR_PT`）起，它每个太平洋日只排队一次，在发送前先把 `screenshots_queued_on` 写入 state（发送失败则清除，因为 worker 和每日扫描都会整体重写 state），所以重复的 tick 不会再次排队，入队失败则在之后每个 tick 重试，直到午夜。它与扫描频率设置无关，因为使用太平洋时间，夏令时也能正确处理。入队失败时，从晚上 10 点起每小时的第一个 tick 发一次 Telegram 提醒，直到成功。太平洋时间早上 8 点有心跳检查：如果 `last_screenshot_run` 超过 30 小时没更新就提醒。工作队列没有死信队列（添加需要部署角色没有的 SQS 权限）。任务每次运行都是增量的：只处理仍然没有已存 JPEG 的未来 booking（日期最近的优先），每次最多拍 6 个，超过 600 秒后不再开始新的截图（工作队列的 visibility timeout 为 1200 秒，高于 900 秒的 Lambda 超时）。Telegram 提醒只列出日期在 3 天内（`_ALERT_WITHIN_DAYS`）的失败 booking；全部成功时不通知。每次运行都会把 `last_screenshot_run`（`at`、`needed`、`captured`、`failed`）写入 state，这样可以区分"静默成功"和"根本没运行"。一直失败的 booking 会在每晚重试直到那一天过去，只有距离那一天不到 3 天时才会提醒。

## Timetable: extra week and blocked days

The timetable shows `LOOKAHEAD_DAYS` (23) days plus `extra_lookahead_days` (state, a multiple of 7, at most `MAX_EXTRA_LOOKAHEAD_DAYS` = 56). The "+ Add 7 days" button under the table calls `PUT /extra-lookahead` with the new total, and the choice persists in state. Scans still cover only `LOOKAHEAD_DAYS`; the extra rows are for planning the `$`/watch checklist, so their cells show no availability. The daily `prep` planner (`booking_agent.py`) scans all unblocked, unprefilled future weekend dates visible in the timetable (`1` through `LOOKAHEAD_DAYS + extra_lookahead_days - 1`), so newly visible or newly unblocked weekends get default checklist values without overwriting dates already in `weekend_target_prefilled_dates`.

A day can be blocked with the per-row Block button (`PUT /blocked-day` with `{date, blocked}`), stored in `blocked_days`. Blocking is enforced in `_normalize_state`, which runs on every load and save: auto-book and watched entries on blocked days are dropped, so the release booker, the prep planner and the UI cannot re-add them. Blocked cells show a cross and ignore clicks (toast: unblock first); the reservation popover for existing bookings still opens. To edit the day again, click Unblock first. Past blocked dates are dropped automatically.

## 时间表：加一周与屏蔽日期

时间表显示 `LOOKAHEAD_DAYS`（23）天，再加上 state 里的 `extra_lookahead_days`（7 的倍数，最多 `MAX_EXTRA_LOOKAHEAD_DAYS` = 56）。表格下方的 "+ Add 7 days" 按钮调用 `PUT /extra-lookahead` 传入新的总数，并持久保存在 state 中。扫描仍然只覆盖 `LOOKAHEAD_DAYS`；新增的行用于提前规划 `$`/关注 checklist，所以那些格子没有可用性数据。每日 `prep` 规划器（`booking_agent.py`）会扫描时间表上所有可见、未屏蔽且尚未预设的未来周末（第 `1` 天到 `LOOKAHEAD_DAYS + extra_lookahead_days - 1` 天），让新显示或刚取消屏蔽的周末自动获得默认 checklist，同时绝不覆盖已在 `weekend_target_prefilled_dates` 中的日期。

每一行的 Block 按钮（`PUT /blocked-day`，参数 `{date, blocked}`）可以把某一天标为 block，存放在 `blocked_days`。屏蔽由 `_normalize_state` 强制执行（每次加载和保存都会运行）：被屏蔽日期上的自动订场和关注条目会被删除，因此抢票、prep 规划器和前端都无法再把它们加回来。被屏蔽的格子显示叉号，点击无效（提示先 unblock）；已有预订的详情弹窗仍可打开。想再编辑那一天，先点 Unblock。过期的屏蔽日期会自动清除。

## On-demand receipt screenshot

When a booking in the Receipts popup has no stored screenshot, the popup shows "Generate screenshot now". It calls `POST /booking-screenshot` with `{booking_id}` (behind Basic Auth), which runs `capture_one_booking_now` synchronously in the API Lambda (one Playwright run, about a minute, within the 900-second timeout of the Function URL), stores the JPEG like the nightly job does, attaches it to every hour of the booking, and the popup reloads. Failures return a 502 with the error text and show a toast; the nightly job still retries independently.

## 即时生成收据截图

Receipts 弹窗里如果某个 booking 还没有截图，会显示 "Generate screenshot now" 按钮。它调用 `POST /booking-screenshot`（参数 `{booking_id}`，需要 Basic Auth），在 API Lambda 里同步运行 `capture_one_booking_now`（一次 Playwright，约一分钟，在 Function URL 的 900 秒超时内），把 JPEG 像夜间任务一样存储并挂到该 booking 的每个小时上，然后弹窗刷新。Lambda 内存配置为 2048 MB（手动设置，不由 `deploy.sh` 管理），因为 1024 MB 时 Chromium 会崩溃；截图失败时会记录页面 URL 和页面前 300 个字符的文本。失败时返回 502 和错误信息并弹出提示；夜间任务仍会独立重试。

## Cancellation icons in the timetable

When a cancel order is confirmed (single slot or "Cancel all time slots for this day"), each affected cell immediately shows an amber spinner (cancel pending). When `/cancel-reservation` succeeds the cell shows a red crossed-circle icon (canceled), which stays until the page reloads or the slot is reserved again; on failure the icon is removed and the usual failure toast and log entry appear. The pending mark lives only in the page (`cancelMarks`); a successful cancel is also recorded in state as `canceled_slots` (date, time, court), exposed per grid slot as `canceled`, so the canceled icon survives reloads until the date passes or the slot is reserved again.

## 时间表中的取消图标

确认取消（单个时段或 "Cancel all time slots for this day"）后，受影响的格子立即显示橙色转圈图标（取消中）。`/cancel-reservation` 成功后，格子显示红色的带斜线圆圈图标（已取消），保留到页面刷新或该时段被重新预订；失败时图标会被移除，并照常显示失败提示和日志。取消中的标记只存在于页面中（`cancelMarks`）；取消成功还会作为 `canceled_slots`（日期、时间、场地）记录在 state 中，并在 grid 的每个 slot 上以 `canceled` 返回，所以已取消图标在刷新后仍然保留，直到那一天过去或该时段被重新预订。
