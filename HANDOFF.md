# QuotaLens 开发交接 · 给 Dot

当前基线为 [Windows 独立版 3.1.2](https://github.com/Ys1-t/QuotaLens/commit/8fffd8c1223925146d1b67e7bfed7880be221078)。以下两项已在该版本复现，**均待修复**，建议作为 3.1.3 的首要任务。先用合成数据补回归测试，再分别修复。保留多账号隔离、已有估值规则和轻量后台。

用户最关心两件事。第一，余额、重置时间和美元估值各有依据，缺字段时不能编造。第二，已看过的页面应立即可用，后台核对时仍能读表、切换筛选和查看曲线。

## 1. 补录期间短暂丢失重置时间

打开「额度曲线 → Codex → 账号额度 → 周额度」。按下表逐条送入同一虚构账号、同一周额度池的读数，**每一步单独生成报告**。R 代表同一个尚未到期的原生重置时间。

| 相对时间 | 来源 | 余量 | 本条重置时间 | 修复后应显示 |
|---|---|---|---|---|
| T | `codex-log` | 35% | R | 35%，重置时间 R |
| T + 19 秒 | `imported` | 35% | 缺失 | 35%，R，标明「上次确认」 |
| T + 32 秒 | `codex-log` | 35% | R | 35%，重置时间 R，移除提示 |

3.1.2 在中间一步显示「未提供重置时间」。只看最后一条会漏掉这个问题。

**从这里排查。** [account_usage.py](windows/account_usage.py) 的 `window_stats` 保留最新读数的 `resetAt`，旧截止时间可能只在 `validUntil` 中。[curveBalance](windows/src/lib/accountCurve.ts) 和 [AccountCurve](windows/src/pages/quotaHistory/AccountCurve.tsx) 只看本条 `resetAt`。检查订阅总览、账号卡片和紧凑列表有无同样的遗漏。

- [ ] 保留最新余量和真实来源。仅在同账号、同池、同周期且上次原生截止时间可核实、未过期时，单独提供展示用的时间、确认时刻和来源。新原生读数优先。
- [ ] 跨账号、跨池、真实回满、周期冲突、时间异常、证据过旧或不确定时不沿用。到期立即撤去旧值。确无依据时明确显示「本次未返回重置时间」。
- [ ] 原始 `resetAt` 仍可为空。`validUntil` 和 [windowExpiry](windows/src/lib/quotaSources.ts) 只约束有效期。不要把推算时间写回账本，或用于提醒、日历、重置排序及托盘。保持真实的 0%、估值所需的 3 个百分点和短时回升过滤规则。

## 2. 隔一会儿切回页面又要等整页加载

使用模拟时钟和可暂停的本地采集响应。先让目标页成功显示一次，切到别页，推进时间，**让下一次读取保持未返回**，切回检查首屏，再放行请求。以下是 3.1.2 的观察结果。

| 页面 | 复现条件 | 当前表现 |
|---|---|---|
| 订阅总览、账号额度、额度曲线 | 距上次报告 29、31、89 秒 | 旧内容仍在，超过 30 秒会后台核对 |
| 同上 | 91 秒，无采样事件 | 内容消失，显示加载提示 |
| 模型版本 | 125 秒，无采样事件 | 表格仍在，后台核对 |
| 模型版本 | 125 秒，期间触发普通额度采样更新 | 表格消失，出现「正在核对本机请求和模型标识」 |

这里有两个独立原因。只改缓存秒数无法覆盖最后一行。

1. [accountUsage.ts](windows/src/lib/accountUsage.ts) 的 `displayReport` 复用了托盘的 90 秒限制。`recentReport` 另有 30 秒刷新阈值。建议分开判断主窗口能否展示上次同日结果、是否需要复核、各额度池是否已经到期。参考[数据面板](windows/src/pages/dashboard/repository.ts)保留成功结果的做法。
2. [quota_poll.py](windows/quota_poll.py) 的 `_poll_accounts` 比较 `previous != visible`，随后 `_poll` 又把普通读数写入合并到 `changed`。[background.rs](windows/src-tauri/src/background.rs) 发出 `quotalens://accounts`，经 [desktopBackground.ts](windows/src/lib/desktopBackground.ts) 触发 `tokei:account-refresh`。[模型版本缓存](windows/src/lib/modelVersions.ts)、[模型版本页面](windows/src/pages/ModelVersions.tsx)和[额度曲线](windows/src/pages/QuotaHistory.tsx)都会清空状态。

**验收清单**

- [ ] 只更新读数时，从采集器到界面明确传递变更类型。保留最近成功结果，原位显示时间和「更新中」，失败时保留数据并提供重试。重复刷新合并请求，保留筛选、选中账号和滚动位置。
- [ ] 切号、移除、归属变化和无法判断类型的事件仍清除相关旧数据，迟到的请求不能覆盖新账号。并发时优先处理身份变化。`committed` 只代表已有报告，不能据此判断身份未变。
- [ ] 覆盖上述四组切页测试，再测刷新失败、跨午夜、系统时钟回拨和额度到期。过期余额不能显示为当前余额。工具用量、数据面板也要检查回切体验。
- [ ] 首次进入且没有可信数据时允许加载。保留托盘 90 秒校验。轻量模式下隐藏主窗口约 25 秒可能释放整个 WebView，冷启动单独验证。避免把完整账本、邮箱、令牌或模型请求明细写入浏览器存储。

## 最小回归命令

在 Windows 仓库根目录执行，依赖准备见 [BUILD.md](BUILD.md)。3.1.2 基线上已运行下列命令，28 项 Python 测试和 67 项前端测试均通过。这些测试用于保护已有规则，仍需为上面的缺字段、后台事件和慢响应场景增加用例。

```powershell
foreach ($file in @('test_codex_truth.py', 'test_quota_mixed_imports.py', 'test_quota_estimate_rebound.py', 'test_quota_poll.py')) {
    python -I -B -X utf8 -m unittest discover -s tests -p $file
    if ($LASTEXITCODE) { throw $file }
}
Push-Location windows
try {
    node --test --test-concurrency=2 tests/account-curve.test.mjs tests/period-switch.test.mjs tests/model-versions.test.mjs tests/quick-quota.test.mjs tests/cockpit-recovery.test.mjs tests/curve-periods.test.mjs tests/estimate-progress.test.mjs tests/native-drops.test.mjs
    if ($LASTEXITCODE) { throw "Frontend tests failed" }
} finally {
    Pop-Location
}
```

交付时说明哪些结果来自测试、哪些还需在 Windows 桌面验证。测试、截图和问题报告只用合成或脱敏数据。
