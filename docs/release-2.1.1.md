## 这次更新了什么

- **合并转发里的附件更容易找全了。** 改进了多层转发中图片、视频和文件的查找，修复了部分转发明细为空、同名附件漏导的问题。上次没下载好的附件，等本地有了完整文件，再点「增量」就能补导。
- **导出的 HTML 在宽屏上更方便看了。** 会话、合并转发、朋友圈、收藏和表情包的搜索、筛选、翻页等操作集中到左侧，可以一键收起。窗口变窄时会自动切回顶栏和底栏，保留筛选条件和当前页。修复了切换布局后日历偶尔点不动的问题。年报沿用原来的布局。
- **启动时先显示完整的加载页。** 加载页跟随亮暗模式和主题色，首页绘制好后平滑展开。新手教程和公告按顺序显示，自动连接和检查更新在后台继续。首次读取失败时可以直接重试。
- **优化了首次打开公告的动画。** 修复了刷新后仍显示「暂无公告」和切换公告时偶尔显示旧配图的问题。

感谢 @creat01 在 [#71](https://github.com/mofan6/Moect/pull/71) 中改进合并转发的附件查找。

## 下载与升级

| 系统 | 安装包或便携版 |
| --- | --- |
| Windows x64 | 安装版 [Moect-2.1.1-Setup-x64.exe](https://github.com/mofan6/Moect/releases/download/v2.1.1/Moect-2.1.1-Setup-x64.exe) · 便携版 [Moect-2.1.1-Windows-x64.zip](https://github.com/mofan6/Moect/releases/download/v2.1.1/Moect-2.1.1-Windows-x64.zip) |
| Mac · Apple Silicon（M 系列） | [Moect-2.1.1-macOS-arm64.zip](https://github.com/mofan6/Moect/releases/download/v2.1.1/Moect-2.1.1-macOS-arm64.zip) |
| Mac · Intel | [Moect-2.1.1-macOS-x86_64.zip](https://github.com/mofan6/Moect/releases/download/v2.1.1/Moect-2.1.1-macOS-x86_64.zip) |
| Linux x86_64 | Debian / Ubuntu [Moect-2.1.1-Linux-amd64.deb](https://github.com/mofan6/Moect/releases/download/v2.1.1/Moect-2.1.1-Linux-amd64.deb) · 便携版 [Moect-2.1.1-Linux-x86_64.tar.gz](https://github.com/mofan6/Moect/releases/download/v2.1.1/Moect-2.1.1-Linux-x86_64.tar.gz) |

Mac 预览版需要 macOS 14 或更高版本。点苹果菜单里的「关于本机」查看芯片，下载对应版本，解压后把 `Moect.app` 拖到「应用程序」。我手头没有 Mac，两个版本都只在 GitHub Actions 对应的 Mac 环境里用演示数据做过测试。应用使用临时签名，尚未经过 Apple 公证。

Mac 和 Linux 版需要打开本地已解密的电脑备份，不能直接连接正在运行的客户端。Mac 也支持未加密的 iPhone 访达备份。

[Windows 源码](https://github.com/mofan6/Moect/tree/v2.1.1) · [Mac 源码](https://github.com/mofan6/Moect/tree/7e3487f415544c61dfc95e70e3d70008e9939bdf) · [Linux 源码](https://github.com/mofan6/Moect/tree/f8638cde046a8fdf6efafa97491e387545208b3a) · [文件校验值](https://github.com/mofan6/Moect/releases/download/v2.1.1/SHA256SUMS.txt)
