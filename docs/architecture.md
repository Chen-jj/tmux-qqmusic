# 架构与内部接口

插件的公开入口是根目录 `qqmusic.tmux`，诊断入口是 `scripts/status.sh`，安装入口是 `install.sh`。功能层通过常驻服务连接，避免把业务逻辑散落在 shell 中。

```text
qqmusic.tmux → build.sh → bootstrap.py → daemon.py
                                         ├─ transport.py → 本机 QQ TCP
                                         ├─ lyrics.py → 只读本地缓存 → decode.js
                                         ├─ layout.py → 时钟、选句、扫光
                                         ├─ status_jobs.py → 其他状态组件缓存
                                         └─ media_watch.pl → 原生媒体、鼠标、系统计数
status.sh / show_info.sh → runtime.py → 仅当前用户访问的 Unix socket
```

## 模块职责

| 模块 | 职责与接口 |
| --- | --- |
| `runtime.py` | 路径、选项默认值、宽度规范化、服务器命名空间、运行时读取、0600 原子 JSON 写入 |
| `bootstrap.py` | 一次性读取 tmux 配置、插入控件、提取状态脚本、绑定点击并启动服务 |
| `daemon.py` | selector 事件循环，管理子进程、订阅、歌词状态与发布；`start / run / stop` 生命周期 |
| `timing.py` | TCP 与本地歌词共用的有限毫秒数值校验，拒绝异常超大时间 |
| `transport.py` | `QQTransport.connect / receive / feed / close`，处理换行 JSON，不发送播放控制 |
| `lyrics.py` | `LyricReader.get_lines(metadata)`，匹配曲目并读取 / 解码 / 缓存时间轴 |
| `layout.py` | `MediaClock`、`Timeline`、`Karaoke`、`FrameTicker`，独立于媒体与文件 I/O |
| `status_jobs.py` | `extract_jobs / restore_jobs / standard_provider` 与状态输出更新，支持重复命令共享缓存 |
| `status.py` | `read_snapshot()`，优先取实时内存状态，磁盘快照回退 |
| `common.sh` | 使用构建时记录的 Python 路径，统一 shell 启动接口 |
| `media_watch.m` | QQ 专属系统媒体补读与原生请求分发 |
| `hover_watch.m` | 鼠标命中、辅助功能几何和不激活的信息浮层 |
| `system_metrics.m` | Mach / IOKit 系统计数 |

## 数据与生命周期

`build/runtime.json` 记录本机构建运行时和初始化配置；`build/python-path` 供 shell 启动器读取。两者为本地生成文件，不加入 Git。

每个 tmux socket 路径计算一个 SHA-256 前 12 位的命名空间，缓存目录内对应 `daemon-*.json`、`state-*.json`、锁文件和 `info-*.sock`。`start --replace` 先核对旧 PID 对应命令，再等待旧服务退出；文件锁保证同一服务器只有一个服务。退出信号通过管道唤醒 selector，并关闭连接与子进程。

Unix socket 请求是单条换行 JSON：`{"type":"snapshot"}` 获取状态；`{"type":"show_info","client":"..."}` 请求该客户端的信息浮层。响应体积、连接数量、请求长度和超时均有界。该协议是本机内部接口，不保证跨版本兼容。

歌词磁盘缓存只用于复用解码结果，写入采用私有临时文件替换。服务快照在歌曲、句或状态变化时写入，并有 30 秒心跳；实时诊断直接从内存取样。运行目录权限为 0700，快照和 Unix socket 权限为 0600。

## 保持功能的约束

- TCP 时钟优先；系统媒体不能覆盖已登录 TCP 的精确进度。
- 原始词时间、16 ms 帧间隔、96 ms 外推上限、间奏保留和 seek 重置规则保持一致。
- 重绘必须指向可见客户端；歌词帧不得重复启动其他状态脚本。
- 自定义状态脚本保持原命令，含 tmux 格式的命令保留原生客户端上下文；只有已验证摘要的标准脚本可用原生计数替代。
- 标题 / 歌手头行与署名过滤不能删除正文中的同名词语。
- 更新模块接口后同时检查调用方，并运行 `bash run_tests` 和 macOS 原生构建。

仓库结构参考 tmux-resurrect 和 tmux-cpu：一个可执行 `.tmux` 入口、内部 `scripts/`、独立 `tests/` / `docs/`、MIT 许可、贡献说明和自动验证。未引入新的运行时包管理器。
