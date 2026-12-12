# tmux-qqmusic

[![CI](https://github.com/Chen-jj/tmux-qqmusic/actions/workflows/ci.yml/badge.svg)](https://github.com/Chen-jj/tmux-qqmusic/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

在 macOS 的 tmux 状态栏显示 QQ 音乐歌词，支持逐词扫光、长句滚动和原生歌曲信息浮层。歌词处理在本机完成，无需登录 QQ 账号，也不请求在线歌词服务。

- 固定宽度的单行歌词，短句居中，长句随已唱位置滚动，间奏保留上一句。
- QRC 逐词时间驱动灰色到绿色的扫光；暂停、停止或退出 QQ 音乐时隐藏控件。
- 悬停约 1 秒或点击歌词区域，显示歌名与歌手；移开鼠标或终端失焦时关闭。
- 常驻服务订阅本机播放进度，按歌词边界和画面变化刷新，无需每帧启动解释器。
- 保留原状态栏组件，并缓存其脚本输出，避免歌词刷新反复启动其他插件。

## 环境要求

- macOS，安装 [Xcode Command Line Tools](https://developer.apple.com/xcode/resources/)（`xcode-select --install`）。
- 原生 QQ 音乐，Bundle ID 为 `com.tencent.QQMusicMac`；已验证客户端 11.11.1（73285）。
- tmux 3.3+（已验证 3.6a）、Python 3.9+、Node.js 18+，均可从 `PATH` 找到。

原生适配器会在安装时编译，无需 `npm install` 或额外 Python 包。歌词需已由 QQ 音乐下载到本地。原生悬停交互已在 Ghostty 验证，其他终端可能因辅助功能接口差异而不可用；远程 tmux 无法读取另一台机器上的 QQ 音乐。

## 安装

### 使用 TPM

在 `~/.tmux.conf` 中，将插件放在 TPM 初始化之前：

```tmux
set -g @plugin 'Chen-jj/tmux-qqmusic'
```

按 `prefix + I` 安装，然后重新加载配置。TPM 会执行仓库根目录的 `qqmusic.tmux`。

### 手动安装

```sh
git clone https://github.com/Chen-jj/tmux-qqmusic.git ~/.tmux/plugins/tmux-qqmusic
```

在 `~/.tmux.conf` 末尾添加：

```tmux
run-shell '~/.tmux/plugins/tmux-qqmusic/qqmusic.tmux'
```

```sh
tmux source-file ~/.tmux.conf
```

也可以在克隆目录运行 `bash install.sh`。安装器默认复制到 `~/.tmux/plugins/tmux-qqmusic`，备份配置并添加 `# BEGIN tmux-qqmusic` / `# END tmux-qqmusic` 加载块，然后启用当前 tmux；重复安装保持一个加载块。配置为软链接时保留链接并编辑目标。

```sh
bash install.sh "$HOME/.tmux/plugins/tmux-qqmusic" "$HOME/.tmux.conf"
```

插件将状态栏设为底部单行，并调整左右栏长度。歌词控件插入右侧日期 `%a` 之前；没有该日期时插入右栏开头。不含 tmux 格式表达式的 `#(...)` 状态脚本转为缓存变量，仍由常驻服务按原 `status-interval` 执行；依赖 `#{session_name}`、`#S` 等客户端上下文或嵌套在条件格式中的命令保持 tmux 原生执行。修改其他插件脚本或状态栏模板后，重新加载 `qqmusic.tmux`。

## 配置

以下选项放在插件加载之前：

```tmux
set -g @qqmusic-max-width 30
set -g @qqmusic-offset-ms 0
```

| 选项 | 默认值 | 说明 |
| --- | --- | --- |
| `@qqmusic-max-width` | `30` | 歌词视口字符格数，限制在 30–500，按两格向上取整，例如 31 → 32 |
| `@qqmusic-offset-ms` | `0` | 歌词偏移毫秒，限制在 −5000–5000；正数提前，负数延后 |
| `@qqmusic-prefix` | `♫` | 诊断及兼容字段前缀；默认控件仍使用 `♫` 作为原生悬停定位标记 |

中文通常占两格；默认视口约容纳 15 个汉字，含图标和分隔符的默认控件共 35 格。选项修改由常驻服务接收。

自定义状态栏可使用 `#{QQMUSIC_WIDGET}`（完整控件）或 `#{QQMUSIC_LYRIC}`（带扫光颜色的歌词视口）。仅播放时显示控件；歌词中的曲名、歌手头行和署名被过滤，正文中出现的同样词语仍保留。

TCP 进度已包含播放器的音频输出补偿，通常无需另外扣除蓝牙或 AirPlay 延迟。QQ 音乐保存的逐曲、逐设备歌词偏移尚未自动导入，可通过 `@qqmusic-offset-ms` 手动校正。

## 诊断与常见问题

```sh
~/.tmux/plugins/tmux-qqmusic/scripts/status.sh --json
```

- `clock_source=qq-transport`：使用本机 TCP 毫秒进度；连接不可用时回退到系统媒体接口，精度会降低。
- `word_timing`：当前歌词含逐词时间；无完整 QRC 时尝试 TCP 当前句回退。
- `hover_available`：原生悬停 API 是否可用；终端需要允许系统要求的辅助功能权限。插件不使用录屏。
- `state=service_not_running`：常驻服务未启动，重新加载插件并检查仓库内 `build.log`。
- `no_lyrics`：先在 QQ 音乐中打开歌曲歌词页，触发下载；同名歌曲仍须通过歌手、专辑等信息唯一匹配。

诊断包含当前曲目及本地路径，分享前请删去个人信息。实时诊断通过仅当前用户可访问的 Unix socket 获取；服务暂不可用时回退到磁盘快照，内容可能较旧。

缓存位于 `${XDG_CACHE_HOME:-~/.cache}/tmux-qqmusic`，构建产物位于仓库内 `build/`。更新或移动 Node.js / Python 安装后执行：

```sh
bash ~/.tmux/plugins/tmux-qqmusic/scripts/build.sh --force
```

## 卸载

先停止当前 tmux 服务器对应的服务：

```sh
python3 ~/.tmux/plugins/tmux-qqmusic/scripts/daemon.py stop
```

从配置中删除插件行或安装器的标记加载块，然后重新加载原配置。安装器的 `.qqmusic-backup-*` 文件保存了原配置。要彻底清除当前服务器中的插件状态，可退出并重新启动 tmux；随后自行删除插件目录和解码缓存。

## 开发与许可

```sh
bash run_tests
bash scripts/build.sh --force  # macOS 原生构建
```

回归覆盖歌词解析与匹配、只读 SQLite WAL、逐词扫光、seek / 暂停 / 切歌、帧调度及状态栏脚本缓存。CI 在 Linux / macOS 运行回归，并检查原生构建、ShellCheck 和 Git 历史中的密钥。

详见 [架构与内部接口](docs/architecture.md)、[本地协议与歌词格式](docs/reverse-engineering.md)、[贡献指南](CONTRIBUTING.md) 和 [隐私与安全](SECURITY.md)。仓库组织参考 [tmux-resurrect](https://github.com/tmux-plugins/tmux-resurrect) 和 [tmux-cpu](https://github.com/tmux-plugins/tmux-cpu)。

插件使用 [MIT 许可](LICENSE)。第三方源码与许可证见 [vendor/README.md](vendor/README.md)。本项目与腾讯及 QQ 音乐无隶属关系。
