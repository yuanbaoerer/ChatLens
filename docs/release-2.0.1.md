# Moect 2.0.1

- **JSON 和 JSONL 也能增量更新了。** 和 HTML 一样，可以追加新消息、补上更早的记录，单个会话和批量导出都支持。
- 上次导出时没下载好的图片、视频等附件，后来在本地有了，点「增量」就能补。即使没有新消息，也不用重新导出整个会话。
- 修复了部分备份因为存在空消息库而打不开的问题。Windows 新建快照时，如果个别消息库损坏，可以先打开可用部分。导出的文件会标明「部分记录」，不能用来做增量更新。
- 改进了图片预览和导出后的图片链接。Windows 移除了单独的「恢复图片读取」。遇到缺图，可以在任务页点「匹配本地原图」，也可以在会话预览里单独选图。
- MCP 支持跨会话搜索、统计消息和关键词、查看和刷新快照。搜索索引也能在设置里随缓存一起清理。
- 修复了 Linux 版在原图刚保存时，预览有时仍显示压缩图的问题。

## 怎么更新已有归档

在「任务」页点原任务旁的「增量更新」，或者点「增量」选择整个归档文件夹。批量导出选最外层目录。旧版 JSON 和 JSONL 归档也可以从文件夹导入，核对账号和历史消息后再更新。

首次导出可以指定时间段。请保留完整的归档文件夹，关闭 ZIP 压缩，不按关键词或消息类型筛选。

## 致谢

感谢 @rfdiosuao 的 [moect-mcp](https://github.com/rfdiosuao/moect-mcp) 为这次 MCP 改进提供了参考。感谢 @PicoHug 通过 [#49](https://github.com/mofan6/Moect/pull/49) 帮忙解决空消息库的兼容问题，也感谢 @zt90nqm 在图片解析方面提供的帮助。谢谢所有参与测试和反馈的朋友。

## 下载与升级

- **Windows 安装版** 下载 `Moect-2.0.1-Setup-x64.exe`，运行安装程序即可升级。
- **Windows 便携版** 下载 `Moect-2.0.1-Windows-x64.zip`，完整解压后运行 `Moect.exe`。
- **Mac 预览版** 下载 `Moect-2.0.1-macOS-arm64.zip`，解压后将 `Moect.app` 拖到「应用程序」。
- **Linux 安装版** 在 Debian 或 Ubuntu 上安装 `Moect-2.0.1-Linux-amd64.deb`。
- **Linux 便携版** 下载 `Moect-2.0.1-Linux-x86_64.tar.gz`，完整解压后运行 `./Moect`。

Windows 版支持 Windows 10 1809 及以上和 Windows 11（64 位）。Mac 版需要 M 系列芯片和 macOS 14 或更高版本，Linux 版适用于 Intel / AMD 64 位图形桌面。

Mac 和 Linux 都支持打开本地已解密的电脑微信 4.x 备份，不能直接连接正在运行的微信。Mac 还支持未加密的 iPhone 访达备份。我手头没有 Mac，这次用 GitHub Actions 的 Apple Silicon 环境和演示数据测试了启动、预览和导出。Mac 应用使用临时签名，尚未经过 Apple 公证。

[Windows 指南](https://github.com/mofan6/Moect/blob/v2.0.1/docs/usage.md) · [Mac 指南](https://github.com/mofan6/Moect/blob/v2.0.1/docs/macos.md) · [Linux 指南](https://github.com/mofan6/Moect/blob/v2.0.1/docs/linux.md)

[Windows 源码](https://github.com/mofan6/Moect/tree/v2.0.1) · [Mac 源码](https://github.com/mofan6/Moect/tree/1acaafa6d556fac2a44a06380c24c712341f0fe9) · [Linux 源码](https://github.com/mofan6/Moect/tree/f8945c89fdfcac496b9de6e47bee07ef404293d2) · [反馈问题](https://github.com/mofan6/Moect/issues)
