# Microlog Telemetry Integration — 2026-11-19

# Microlog 遥测接入 — 2026-11-19

Kejia approved direct Microlog REST API integration for Pickleball, Achieve3000, and Find My battery monitoring, using the gydd.com Microlog account and no MCP calls.

Kejia 批准为 Pickleball、Achieve3000 和 Find My 电池监控直接接入 Microlog REST API，使用 gydd.com Microlog 账户，不使用 MCP call。

Pickleball now emits one sanitized event for selected scheduled Lambda invocations. The deployment scripts load the global Microlog environment before the project environment and propagate Microlog settings into the Lambda environment without widening IAM permissions.

Pickleball 现在会为选定的 Lambda 定时调用发送一条脱敏事件。部署脚本会先加载全局 Microlog 环境，再加载项目环境，并把 Microlog 配置传入 Lambda 环境变量，不扩大 IAM 权限。

Unit tests pass. After Kejia refreshed and re-enabled the gydd.com API key, a sanitized integration-test event was accepted by Microlog. Lambda deployment has been executed and verified.

单元测试已通过。Kejia 刷新并重新启用 gydd.com API key 后，Microlog 已接受一条脱敏的集成测试事件。Lambda 部署已执行并验证完成。

Status: code, tests, credentials, live API validation, and Lambda deployment are complete.

状态：代码、测试、凭据、实时 API 验证以及 Lambda 部署均已完成。
