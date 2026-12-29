## 这次更新了什么

- 新增「插件」页，支持在线安装、本地导入、更新和卸载插件。
- 会话和收藏都能导出语音转写了。安装并启用「语音转文字」后，可选「语音和文字」或「仅文字」。转写在本机完成，无需独立显卡，语音多时导出会慢一些。
- 新增「个人与双人年报」。在「插件」里打开开关，就能按年份回看聊天记录，导出离线 HTML 或保存 PNG 海报。年报已内置，默认关闭。
- 朋友圈教程补充了慢速浏览缓存高清图的方法。刷新资源快照后，点任务记录旁的问号，展开「按月查看图片」，就能看到每个月有多少高清图、缩略图和缺失图片。
- 优化了启动速度、新手教程和部分选择按钮的动画。

语音转文字使用 SenseVoice Small，插件单独下载。不装也能照常导出。[插件使用说明](https://github.com/mofan6/Moect/blob/v2.1.0/docs/plugins.md) · [手动下载语音插件](https://github.com/mofan6/Moect-Plugins/releases/tag/plugin-sensevoice-v1.0.0)

感谢 @xsir2333 推荐语音转写模型（[#62](https://github.com/mofan6/Moect/issues/62)），也感谢 @jackdhch 分享朋友圈图片缓存的实测结果和按月统计的建议（[#63](https://github.com/mofan6/Moect/issues/63)）。

## 下载与升级

| 系统 | 安装包或便携版 |
| --- | --- |
| Windows x64 | 安装版 [Moect-2.1.0-Setup-x64.exe](https://github.com/mofan6/Moect/releases/download/v2.1.0/Moect-2.1.0-Setup-x64.exe) · 便携版 [Moect-2.1.0-Windows-x64.zip](https://github.com/mofan6/Moect/releases/download/v2.1.0/Moect-2.1.0-Windows-x64.zip) |
| Mac · Apple Silicon（M 系列） | [Moect-2.1.0-macOS-arm64.zip](https://github.com/mofan6/Moect/releases/download/v2.1.0/Moect-2.1.0-macOS-arm64.zip) |
| Mac · Intel | [Moect-2.1.0-macOS-x86_64.zip](https://github.com/mofan6/Moect/releases/download/v2.1.0/Moect-2.1.0-macOS-x86_64.zip) |
| Linux x86_64 | Debian / Ubuntu [Moect-2.1.0-Linux-amd64.deb](https://github.com/mofan6/Moect/releases/download/v2.1.0/Moect-2.1.0-Linux-amd64.deb) · 便携版 [Moect-2.1.0-Linux-x86_64.tar.gz](https://github.com/mofan6/Moect/releases/download/v2.1.0/Moect-2.1.0-Linux-x86_64.tar.gz) |

Mac 预览版需要 macOS 14 或更高版本。点苹果菜单里的「关于本机」查看芯片，下载对应版本，解压后把 `Moect.app` 拖到「应用程序」。我手头没有 Mac，两个版本都只在 GitHub Actions 对应的 Mac 环境里用演示数据做过测试。应用使用临时签名，尚未经过 Apple 公证。

Mac 和 Linux 版需要打开本地已解密的电脑备份，不能直接连接正在运行的客户端。Mac 也支持未加密的 iPhone 访达备份。

[Windows 源码](https://github.com/mofan6/Moect/tree/v2.1.0) · [Mac 源码](https://github.com/mofan6/Moect/tree/2857b72df97380b543813fcfe4dd4ca62f35b308) · [Linux 源码](https://github.com/mofan6/Moect/tree/75ac091695f36d9c49be8c8963edaa6e5da5f55c) · [文件校验值](https://github.com/mofan6/Moect/releases/download/v2.1.0/SHA256SUMS.txt)
