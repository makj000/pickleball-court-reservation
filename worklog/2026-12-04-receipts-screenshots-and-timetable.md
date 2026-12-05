# Receipts, Screenshots and Timetable — 2026-11-21 to 2026-12-04

# 收据、截图与时间表 — 2026-11-21 至 2026-12-05

Requested and done: a "Cancel all time slots for this day" button in the reservation pop-up (8506fc0). Kejia asked why the weekend receipts PDF missed the Sunday 10:00 booking. The PDF now adds a placeholder page (date, time, court, account, booking ID, rec.us link) for any booking without a screenshot. The nightly screenshot failures were root-caused to rec.us auto-opening a login modal that hid the "Log in" button, and the login flow was fixed (bae73fa).

已请求并完成：在预订弹窗中加入 "Cancel all time slots for this day" 按钮（8506fc0）。Kejia 询问为什么周末收据 PDF 缺少周日 10:00 的订场。现在 PDF 会为没有截图的 booking 添加占位页（日期、时间、场地、账号、booking ID、rec.us 链接）。夜间截图反复失败的根因是 rec.us 自动弹出登录窗口，遮住了 "Log in" 按钮，登录流程已修复（bae73fa）。

Rejected direction: sending calendar invitations from a second Google account with add-only access. Kejia: "This is too much work and it makes this a multi-step setup. Then it's not worth it. Let's revert this change. Still send invitations from the original account." The change was reverted; invites still go through the Apps Script web app as the original account.

被否决的方向：从第二个 Google 账号发送日历邀请并限制为只能添加。Kejia 的原话："This is too much work and it makes this a multi-step setup. Then it's not worth it. Let's revert this change. Still send invitations from the original account." 该改动已撤销；邀请仍通过 Apps Script web app 以原账号身份发送。

Decisions: screenshots notify only on failure. The screenshot job moved from the morning report phase to 10 PM PT so failures can be handled the same night. Kejia approved fixes 2, 4, 5 and then option 2 for point 3. Result (b6fb4c3): queued once per Pacific day with a marker written before the send, retried until midnight, hourly enqueue-failure alert, `last_screenshot_run` recorded, soonest bookings first, failure alerts only for bookings within 3 days, and an 8 AM heartbeat alert if the job has not run for 30 hours. Still open: the work queue has no dead-letter queue, because the deployer role lacks the SQS permissions and permissions were not widened.

决定：截图只在失败时通知。截图任务从早上的 report 阶段移到太平洋时间晚上 10 点，以便当晚处理失败。Kejia 批准了第 2、4、5 点，并为第 3 点选择了方案 2。结果（b6fb4c3）：每个太平洋日只排队一次（发送前先写标记），失败则重试到午夜，入队失败每小时提醒，记录 `last_screenshot_run`，日期近的优先，只对 3 天内的 booking 失败提醒，任务 30 小时没运行则早上 8 点心跳提醒。仍未解决：工作队列没有死信队列，因为部署角色没有 SQS 权限，也没有放宽权限。

Timetable (7819a66): "+ Add 7 days" under the table (persisted `extra_lookahead_days`, max 56) and a per-day Block (`blocked_days`; auto-book and watch entries on blocked days are dropped in state normalization; cells show a cross; unblock first to edit). Known gaps: Telegram add commands still report success for blocked days, Telegram `book_slot` ignores Block, Block does not cancel bookings, and a click during a running scan can be overwritten by stale state.

时间表（7819a66）：表格下方的 "+ Add 7 days"（持久化 `extra_lookahead_days`，最多 56）以及每天的 Block（`blocked_days`；被屏蔽日期的自动订场和关注条目在 state 归一化时被删除；格子显示叉号；要编辑必须先 unblock）。已知缺口：Telegram 添加指令对被屏蔽日期仍报告成功，Telegram `book_slot` 不受 Block 约束，Block 不会取消预订，扫描运行期间点击可能被旧状态覆盖。

On-demand screenshots (db43d0f, 4b32aa4): the Receipts popup shows "Generate screenshot now" for bookings without one (`POST /booking-screenshot`). The first attempts failed because Chromium crashed at 1024 MB, so Lambda memory was raised to 2048 MB with Kejia's approval (set manually, not by `deploy.sh`). Kejia confirmed it works.

即时截图（db43d0f、4b32aa4）：Receipts 弹窗里没有截图的 booking 显示 "Generate screenshot now"（`POST /booking-screenshot`）。最初失败是因为 1024 MB 时 Chromium 崩溃，经 Kejia 批准把 Lambda 内存提高到 2048 MB（手动设置，不由 `deploy.sh` 管理）。Kejia 确认已可用。

Google OAuth question: the repo uses no OAuth client; calendar invites use an Apps Script web app whose GCP project is "Default". The "Pickleball Court Reservation" Cloud project is under the original account and is not linked, so its OAuth client can be disabled, then deleted after a few days. Kejia has not yet reported doing this.

Google OAuth 问题：代码不使用 OAuth client；日历邀请走 Apps Script web app，其 GCP project 为 "Default"。"Pickleball Court Reservation" Cloud project 在原账号下，没有关联，所以它的 OAuth client 可以先停用、几天后删除。Kejia 尚未反馈是否已操作。

Known unrelated test failures: 7 release-probe tests, plus one date-dependent holiday-reminder test since Christmas is within 22 days. To verify next: the 10 PM run in CloudWatch (one "Queued booking_screenshots.", under 900 seconds, `last_screenshot_run` set). Status: all code committed, deployed and pushed.

已知无关的测试失败：7 个 release-probe 测试，以及一个与日期相关的假日提醒测试（圣诞节在 22 天内）。待验证：CloudWatch 中的 10 PM 运行（一次 "Queued booking_screenshots."，900 秒内，`last_screenshot_run` 已写入）。状态：所有代码已提交、部署并推送。

Cancellation icons (2a632c8, d184383): timetable cells show an amber spinner while a cancel is pending and a red ⊘ once it succeeds. The cancelled mark was first client-only and vanished on reload, so successful cancels are now recorded server-side in `canceled_slots` (dropped when the day passes or the slot is booked again) and returned as `canceled` on grid slots. The earlier Dec 6, 10:00 AM, Court 5 cancellation was backfilled into live state with Kejia's approval.

取消图标（2a632c8、d184383）：取消进行中时格子显示琥珀色转圈，成功后显示红色 ⊘。已取消标记最初只存在前端，刷新就消失，所以现在成功的取消会记录到服务端 `canceled_slots`（日期过去或该时段被重新预订后清除），并作为网格时段的 `canceled` 返回。此前 12 月 6 日 10:00 AM、Court 5 的取消经 Kejia 批准已补写入线上 state。
