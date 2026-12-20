# Work Log

## 2026-12-19 — Checkout, weekend planning and ECR retention

## 2026-12-19 — 付款、周末规划与 ECR 镜像保留

For January 2, the 8 AM order failed at checkout, 9 AM was confirmed on Court 6 with $4 credit, and 10 AM was watch-only. New Year’s Day triggered watch-only defaults for January 2–3. By 10:23 PM PST on December 19, January 3 had all three morning slots enabled for auto-booking.

1 月 2 日的 8 点订单付款失败，9 点使用 4 美元余额订到 6 号场，10 点仅关注。元旦触发了 1 月 2 日和 3 日的只关注默认设置。截至 12 月 19 日晚上 10:23（PST），1 月 3 日三个早间时段都已启用自动预订。

The release logs show 18 successful Stripe payments without a rec.us card ID. The same request format succeeded on November 8 and failed on December 5 and 19 with a card-selection error. This suggests a validation change, but no formal specification change was confirmed. Deployed `dfded38` selects the saved card before checkout and uses its Stripe reference for confirmation. Tests used simulated payments. A live card charge remains unverified.

放场日志中有 18 笔未传 rec.us 卡片 ID 的 Stripe 成功付款。相同格式的请求在 11 月 8 日成功，12 月 5 日和 19 日均因未选卡失败。校验规则可能有变，尚未证实正式接口规范有改动。已部署的 `dfded38` 在结账前选卡，并使用同一张卡的 Stripe 引用确认付款。测试使用模拟付款，尚未验证真实扣款。

Daily prep checks the visible calendar, including extra weeks, and skips blocked or previously prefilled dates. No schedule or permission changes are needed for planning. More visible dates can increase model input and per-date writes. Manual choices without a prefill marker can still receive additional paid targets. The evening state check found no unblocked future weekend dates awaiting defaults. The full local suite passed all 168 tests.

每日规划检查整个可见日历，包括扩展周，跳过已屏蔽或已预填日期。规划无需更改调度或权限。可见日期越多，模型输入和按日期写入的次数可能越多。手动选择但没有预填标记的日期仍可能被增添付费时段。晚间检查未发现待预填的未屏蔽周末日期。本地全部 168 项测试通过。

At the initial December cost check, ECR storage accounted for $3.0429 of $3.0488 tagged Pickleball spend. After granting repository-scoped `ecr:BatchDeleteImage`, we deleted the 207 approved digests and verified six remained. Lambda was active and the HTTP preflight returned 204. Published version dependencies could not be enumerated and the owner accepted that risk. Actual savings await billing data. Commit `1c01954` previews retention after deployment. Future deletions require separate approval.

12 月首次查账时，Pickleball 标签下的 3.0488 美元费用中有 3.0429 美元来自 ECR 存储。获得限定到该仓库的 `ecr:BatchDeleteImage` 权限后，已删除批准清单上的 207 个摘要并确认剩余 6 个。Lambda 运行正常，HTTP 预检返回 204。无法列出已发布版本的依赖，用户已接受该风险。实际节省金额待账单确认。`1c01954` 在部署后生成保留预览，后续删除仍需单独批准。

- [2026-12-04 - Receipts, screenshots and timetable](worklog/2026-12-04-receipts-screenshots-and-timetable.md)  
  [2026-12-04 - 收据、截图与时间表](worklog/2026-12-04-receipts-screenshots-and-timetable.md)

# 工作日志

- [2026-11-19 - Microlog telemetry integration](worklog/2026-11-19-microlog-telemetry.md)<br>
  [2026-11-19 - Microlog 遥测接入](worklog/2026-11-19-microlog-telemetry.md)

- [2026-11-14 - Booking false-failure diagnosis](worklog/2026-11-14-booking-false-failure.md)  
  [2026-11-14 - 预订误报失败诊断](worklog/2026-11-14-booking-false-failure.md)
