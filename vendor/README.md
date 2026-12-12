# 第三方源码

依赖随仓库提供，无需联网安装运行时包。修改第三方文件时保留版权和许可证。

| 依赖 | 版本 / 来源 | 文件 | 许可证 |
| --- | --- | --- | --- |
| [qrc-decoder](https://github.com/apoint123/qrc-decoder) | npm 1.0.2 | `qrc-decoder.cjs`, `LICENSE.qrc-decoder` | MIT |
| [pako](https://github.com/nodeca/pako) | npm 2.1.0 | `pako.cjs`, `LICENSE.pako` | MIT / Zlib |
| [mediaremote-adapter](https://github.com/ungive/mediaremote-adapter) | 0.9.1，commit `ca788dc4375c50433e64c7891a8002eda2018a3d` | `mediaremote-adapter/` | BSD 3-Clause |

qrc-decoder 的 CommonJS 导入路径改为同目录 `pako.cjs`。两个 npm 下载包的 SHA-256：

```text
qrc-decoder@1.0.2  89d79d45552610efa6e00d93c4630103b51a2b371cf71e9221b11a781c2638be
pako@2.1.0        49fedc8866b4abfc8e71dc7fe75ad4ef1ff1ac9601b0642cff88ee5bf2338709
```

mediaremote-adapter 仅保留原生适配器实际需要的 globals、私有 MediaRemote 桥接和 utility helpers。未使用的上游命令行工具、播放控制入口、测试与 Debounce 文件已删除。保留的六个头文件 / 源文件与 LICENSE 均与上述固定提交一致；QQ 专属查询所需的 per-client 函数声明、加载及回调说明由该提交提供。

本项目的 `scripts/media_watch.pl` 使用系统 Perl 加载框架，桥接方式参考上游 DynaLoader 实现；其来源说明保留在文件头。
