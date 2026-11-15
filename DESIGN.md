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

When an organization-credit payment returns HTTP 200 with status `pending`, the booking path pauses reservation retries and polls the specific booking ID six times, one second apart, using a short timeout for each request. A confirmed, non-canceled booking is treated as success even if the payment record is still pending; retries resume only when no valid booking appears after the bounded attempts.

当 organization-credit 付款返回 HTTP 200 且状态为 `pending` 时，预订流程会暂停重复提交 reservation，以一秒间隔轮询对应的 booking ID 六次，并为每次请求设置较短的超时。只要 booking 已确认且未取消，即使 payment 记录仍是 pending，也会判定预订成功；只有在限定次数内没有出现有效 booking 时，才会恢复重试。

**Telegram bot:** inbound message → `/telegram` webhook → Lambda passes conversation to
Claude API with tool definitions → Claude calls tools (add/remove watches, trigger scan,
check state) → Lambda executes tools → reply sent back via Telegram Bot API.

**Notifications:** `notify()` attempts SMS (SNS), email (SES), and Telegram independently
in sequence; each failure is logged and swallowed so the others still fire.
