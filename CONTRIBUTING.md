# 贡献指南

欢迎提交问题或 Pull Request。功能依赖本机 QQ 音乐与 macOS 私有媒体接口，报告问题时请注明 macOS、QQ 音乐、tmux 和终端版本，以及最小复现步骤。

## 本地验证

```sh
bash run_tests
bash scripts/build.sh --force
```

测试仅需要 Python 3.9+ 和 Node.js 18+；原生构建需要 macOS 与 Xcode Command Line Tools。如果已安装 ShellCheck，`run_tests` 同时执行 shell 静态检查。CI 检查 Linux / macOS 回归、原生构建、shell 和密钥泄漏。

修改时保持模块边界，参考 [架构文档](docs/architecture.md)。格式沿用现有文件和 `.editorconfig`，无需为了重构批量改写第三方源码。新增依赖需记录来源、版本和许可证。

测试应使用临时数据库、合成归档或自造歌词，避免纳入真实账号、播放列表、缓存和诊断快照。涉及渲染或交互的修改应补充相关实际行为验证，并说明测试覆盖范围。

## 提交问题

提供复现步骤、预期行为、实际行为和相关版本。需要诊断时运行 `scripts/status.sh --json`，仅粘贴相关字段；分享前移除曲目、用户目录和本地 socket 路径。请勿提交完整 `.tmux.conf`、QQ 数据库或原始账号归档。

安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。
