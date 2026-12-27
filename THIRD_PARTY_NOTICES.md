# 来源与许可

## Tokei

QuotaLens 的 Windows 应用、采集器、工具计量、年度回顾、部分插画与本地化内容基于 cclank 和 Tokei 贡献者的 [Tokei v1.0.66](https://github.com/cclank/tokei/tree/v1.0.66)，基线提交为 [cecc9e6](https://github.com/cclank/tokei/commit/cecc9e69b967287c30eef0aa84e51f14fcfec1dc)。上游在 [README](https://github.com/cclank/tokei/blob/v1.0.66/README.md#license) 声明使用 MIT。对应的声明和许可全文保留在 [LICENSE](LICENSE)。感谢上游作者和所有贡献者。

QuotaLens 单独维护账号管理、额度历史、用量归属、离线补录和 Windows 界面。上游许可声明适用于其中来自 Tokei 的部分。此文件没有为 QuotaLens 新增代码另行授予统一的对外分发许可。

## Cockpit Tools

作者为 jlcodes99 和 Cockpit Tools 贡献者。依据 [Cockpit Tools v1.6.9 的许可声明](https://github.com/jlcodes99/cockpit-tools/blob/v1.6.9/README.md#许可证)，以下改编表按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans) 标注和共享，须署名、限非商业使用并以相同方式共享。商业用途需另行取得作者的书面授权。

- `windows/quota_cockpit_cache.py` 的 `_ENUM` 参考 [models.rs](https://github.com/jlcodes99/cockpit-tools/blob/v1.6.9/src-tauri/src/modules/antigravity_token_usage/models.rs#L89-L146) 的 57 个模型编号，按 24 个模型族重新分组并简化名称。便携包中对应文件为 `collector/quota_cockpit_cache.py`。
- 为读取用户主动选择的本机历史记录，`windows/src-tauri/src/collector.rs` 的 `cache_tag` 遵循 [scanner_cache.rs](https://github.com/jlcodes99/cockpit-tools/blob/v1.6.9/src-tauri/src/modules/antigravity_token_usage/scanner_cache.rs#L374-L385) 的路径哈希与缓存命名约定。其余读取器兼容本机数据库、日志及导出格式。安装包不含 Cockpit 客户端。

## 图标、品牌与依赖

- OpenAI 图形来自 [Lobe Icons](https://github.com/lobehub/lobe-icons/blob/master/packages/static-svg/icons/openai.svg)，版权归 LobeHub 所有，使用 MIT 许可。许可全文位于源码的 `windows/OPENAI-ICON-LICENSE.txt` 和发行目录的 `OPENAI-ICON-LICENSE.txt`。
- 产品名和服务标识用于识别兼容的第三方工具，各自商标归权利人所有。QuotaLens 由独立维护者提供。
- Windows 便携包包含 CPython、zstandard、cryptography、cffi 和 pycparser。许可文件随运行时保存在 `python/LICENSE.txt` 和各自的 `python/Lib/site-packages/*.dist-info/licenses/`。
- 前端与桌面依赖版本见源码的 `windows/pnpm-lock.yaml`、`windows/src-tauri/Cargo.lock`。发行包的 `THIRD_PARTY_LICENSES.txt` 汇集构建时从本地依赖中提取的许可和版权声明。
