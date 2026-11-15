# 2026-11-14 - Booking False-Failure Diagnosis

# 2026-11-14 - 预订误报失败诊断

## Request

## 用户请求

Kejia asked why the November 14 morning booking run failed again.

Kejia 询问为什么 11 月 14 日早晨的预订再次失败。

## Findings

## 调查结果

The booking run started on time. At 8:00:03 AM America/Los_Angeles, the three accounts submitted Court 6 requests for November 28 at 8:00, 9:00, and 10:00 AM. rec.us created all three orders and returned HTTP 200 for payment.

抢票按时开始。America/Los_Angeles 时间上午 8:00:03，三个账户分别提交了 11 月 28 日上午 8:00、9:00 和 10:00 的 Court 6 请求。rec.us 为三笔请求都创建了订单，并为付款返回 HTTP 200。

Each organization-credit payment response had status `pending`. The verifier accepts final payment statuses but does not reconcile a pending organization-credit payment against the resulting rec.us booking, so it incorrectly marked all three attempts as failed. Later retries received HTTP 409 because the first requests had already reserved the slots.

每笔 organization-credit 付款响应的状态都是 `pending`。验证逻辑只接受最终付款状态，却不会用随后生成的 rec.us 预订来核对 pending 的 organization-credit 付款，因此错误地把三次尝试都标记为失败。后续重试收到 HTTP 409，是因为最初的请求已经占用了这些时段。

A direct read-only rec.us lookup confirmed three successful reservations: Court 6 at 8:00, 9:00, and 10:00 AM on November 28, one per account. Anthropic credit was unrelated to this incident.

对 rec.us 进行只读查询后，确认 11 月 28 日 Court 6 的上午 8:00、9:00 和 10:00 三笔预订均已成功，每个账户一笔。本次问题与 Anthropic credit 无关。

## Status

## 当前状态

Diagnosis is complete. No booking code was changed in this session. The follow-up fix is to reconcile pending organization-credit payments with the resulting booking before declaring failure and retrying.

诊断已完成。本次没有修改预订代码。后续修复方向是在宣布失败并重试之前，用实际生成的预订核对 pending 的 organization-credit 付款。

## Correction After User Clarification

## 用户澄清后的更正

Kejia clarified that the November 14 release session should have targeted Sunday, November 29, not Saturday, November 28. The live checklist confirmed November 29 had all three auto-book times selected and November 28 had none.

Kejia 澄清，11 月 14 日的 release session 应该抢 11 月 29 日星期日，而不是 11 月 28 日星期六。线上 checklist 也确认 11 月 29 日勾选了三个 auto-book 时段，而 11 月 28 日没有任何勾选。

The root cause is an off-by-one date bug in `_run_release_probe_session()`: it uses `today + 14 days`, producing November 28, while the planner and intended release workflow define the next-morning target as `today + 15 days`, producing November 29. The system therefore ignored the intended checklist date and booked the wrong day. The payment-verification false failure remains a second bug, but it was not the reason the wrong date was selected.

根本原因是 `_run_release_probe_session()` 中的日期差一天 bug：它使用 `today + 14 days`，得到 11 月 28 日；而 planner 和预期 release 流程把次日抢票目标定义为 `today + 15 days`，应得到 11 月 29 日。因此系统忽略了预期 checklist 日期，并预订了错误的一天。付款验证误报失败仍然是第二个 bug，但它不是选择错误日期的原因。

Current status: three Court 6 reservations exist on November 28 at 8:00, 9:00, and 10:00 AM. Fixing and deploying the date calculation, and canceling those exact reservations, require user direction.

当前状态：11 月 28 日 Court 6 的上午 8:00、9:00 和 10:00 已存在三笔预订。修复并部署日期计算，以及取消这三笔具体预订，都需要用户指示。

## Second Correction After Date Check

## 核对日期后的第二次更正

Kejia corrected the weekday assumption: November 14, 2026 was Saturday, so the correct `+14 days` release target was Saturday, November 28. The release-date calculation was correct and the three November 28 bookings were intended.

Kejia 更正了星期判断：2026 年 11 月 14 日是星期六，因此正确的 `+14 days` release 目标是 11 月 28 日星期六。release 日期计算没有错误，三笔 11 月 28 日预订也是预期目标。

A forced live scan of November 29 returned zero slots for the entire day, and the cached state had no November 29 availability entry. This is consistent with November 29 not yet being released.

对 11 月 29 日执行强制线上扫描后，整天返回 0 个 slot，缓存状态中也没有 11 月 29 日的 availability 记录。这与 11 月 29 日尚未开放一致。

The remaining confirmed bug is payment reconciliation: rec.us created the reservations while organization-credit payments still reported `pending`, and the monitor incorrectly declared failure and retried. The correct repair is to stop reservation retries after HTTP 200/pending, poll authoritative booking records briefly, and treat a matching account/date/time/court booking as success even if the payment record remains pending.

剩余的已确认 bug 是付款核对：rec.us 已创建预订，但 organization-credit 付款仍报告 `pending`，monitor 因此错误地宣布失败并重复尝试。正确修复方式是在 HTTP 200/pending 后停止重复提交预订，短暂轮询权威 booking 记录；只要找到匹配账户、日期、时间和场地的 booking，即使 payment 仍为 pending，也应判定成功。

## Repair and Deployment

## 修复与部署

The booking client now extracts the exact booking ID from the successful order and, for a fully organization-credit-funded payment that remains pending, polls that specific booking up to six times at one-second intervals. A confirmed, non-canceled booking is treated as success, preventing duplicate reservation attempts. Transient lookup errors remain bounded and do not abort reconciliation prematurely.

预订客户端现在会从成功订单中提取精确的 booking ID；当付款完全由 organization credit 支付且状态仍为 pending 时，它会以一秒间隔最多查询该 booking 六次。已 confirmed 且未取消的 booking 会被判定为成功，从而避免重复预订。短暂的查询错误会被限制在有界范围内，不会过早中止核对。

The regression coverage includes later confirmation, bounded failure, transient lookup errors, canceled bookings, and free-order behavior. The focused suite passed 23 tests. `DESIGN.md` was updated, the design review findings were resolved, and deployment completed successfully. Lambda reported `Active` and `LastUpdateStatus: Successful`; post-deployment logs showed no new execution errors.

回归覆盖包括延迟确认、有界失败、短暂查询错误、已取消 booking 和免费订单行为。聚焦测试套件通过了 23 项测试。`DESIGN.md` 已更新，设计审查发现的问题已解决，部署也已成功完成。Lambda 报告 `Active` 和 `LastUpdateStatus: Successful`；部署后日志未显示新的执行错误。
