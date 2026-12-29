# Moect 插件审核和上架

[投稿列表](https://github.com/mofan6/Moect/issues?q=is%3Aissue%20%22%5B%E6%8F%92%E4%BB%B6%5D%22%20in%3Atitle) · [自动检查](https://github.com/mofan6/Moect/actions/workflows/plugin-submission.yml) · [投稿规范](https://github.com/mofan6/Moect/blob/main/docs/plugin-submission.md)

## 日常操作

推荐在 [Moect 发布中心](publisher.md#插件管理) 的「插件管理」里完成审核、打包和发布。下文命令仅供维护脚本或故障排查使用。

## 功能插件统一流程

语音转文字和后续独立功能插件共用同一份模板。内置年报只随主程序更新，原 ID `annual-report` 已保留，不用于投稿或发布。插件源码保存在独立的 `Moect-Plugins` 工作目录，构建产物不进入主程序。

1. 在插件工作目录按 `README.md` 使用 `build_plugin.py new` 建目录，填写 `plugin.json`、`bundle.toml`、许可和功能实现。插件 ID 固定不变，版本使用 `X.Y.Z`。
2. 用 `python -B build_plugin.py build <id>` 生成 ZIP 和清单。审核后，在各端的 `core/plugin_registry.py` 登记清单，接入对应的功能与权限，重新构建[发布中心](publisher.md#构建与验证)。变更文件结构、界面脚本或接口前，先适配主程序。
3. 在「插件目录」选中对应插件，核对 ID、版本和 ZIP 后上架。发布中心先核对 `mofan6/Moect-Plugins` 仓库的 `plugin-{id}-vX.Y.Z` 正式发布及附件，再上传分片，最后写入 Cloudflare 的 `plugins/{id}/v1.json`。每个 ID 只维护一条当前记录。
4. 后续版本点击「检查全部更新」或单独检查，在「投稿审核 → 待审核」中逐版审核。用临时用户目录测试在线安装、停用后升级、重启、下架和卸载。下架保留已安装副本，恢复上架会重新核对附件。

命令行运行 `python -B scripts/publish_plugins.py ../Moect-Plugins/dist` 只做本地检查，可加 `--plugin <id>` 指定单个插件。上传必须指定一个 ID。审核通过后加 `--publish` 发布至 GitHub 和 R2，或加 `--upload-r2` 核对已有 GitHub 附件后同步 R2。同版本禁止覆盖。

## 投稿审核

在 GitHub 查看投稿 Issue 和对应编号的检查结果。核对作者、仓库、40 位提交 SHA、协议授权、功能描述和数据权限，确认正在审核的版本与通过检查的版本一致。编辑后的 Issue 需要重新检查。涉及脚本、语音模型、聊天数据或联网的新接口需单独评审。自动检查通过不会触发签名。

所有上架插件统一由 Moect 官方分发。每个新版本都需重新审核，重点检查用户信息安全及 Windows、macOS、Linux 三端兼容性。配色主题仅从指定提交获取 `plugin.json` 和 `LICENSE`，不会执行投稿人的脚本。语音转文字等带运行库的插件还需逐个平台核对文件清单。

## 检查配色主题原仓库的新版本

上架后，发布中心以插件 ID 识别同一个插件，并将其与首次审核的源仓库关联。每个仓库根目录对应一个插件。作者只需为新版发布正式 Release，并确保该标签下的 `plugin.json` 沿用原 ID、填写递增的三段版本号。建议使用 `v1.2.3` 一类标签。发布中心可整理部分常见的版本前缀和简写，无法唯一识别的标签需要作者修正。

在「插件目录」检查更新后，打开「投稿审核 → 待审核」。校验阶段会对比发布附件与指定提交的 `plugin.json` 和 `LICENSE`。推荐提供一个仅含这两个文件的 ZIP。没有独立附件时，GitHub 默认生成的源码 ZIP 也要满足相同的导入要求。若文件不一致、ID 被改、发布标签移动或同一版本被替换，应重新核对，不要用新 ID 重复上架。

审核通过后，签名目录仍只有该 ID 的一条当前记录。在线更新由 Cloudflare 提供，手动下载打开对应版本的源仓库发布页。没有绑定源发布页的旧版本使用 Moect-Plugins 的对应版本发布页。下架、重新上架或正常更新均不会在客户端创建重复条目。

## 配色主题的构建和发布

在 Moect-Windows 源码目录打开项目 Python 环境。在下方替换仓库、提交、ID 和版本。先运行第一条构建命令检查生成的 ZIP 和 SHA-256。核对内容及许可证后再运行带 `--publish` 的命令。不要在 GitHub Actions 中配置本机发布凭据。

```powershell
$pluginArgs = @('--repo', 'OWNER/REPO', '--commit', '40位提交SHA', '--id', 'ocean-blue', '--version', '1.0.0', '--output', '../Moect-Plugins/community')
python -B scripts/publish_community.py @pluginArgs
if ($LASTEXITCODE -ne 0) { throw '构建失败，停止发布' }
```

```powershell
python -B scripts/publish_community.py @pluginArgs --publish
if ($LASTEXITCODE -ne 0) { throw '发布失败，请先核对目录版本' }
```

发布工具使用本机 Git 中的仓库所有者账号，在 `mofan6/Moect-Plugins` 创建独立的 `plugin-{id}-v{version}` 发布页。签名与 Cloudflare 授权来自本机发布中心。先验证 GitHub 附件的文件名、大小与 SHA-256，再上传相同的包并更新 R2 签名目录 `plugins/catalog-v1.json`。插件不会被设为主程序的最新版本。

若 GitHub 已发布但 R2 上传失败，可按相同步骤重试。仅复用文件完全一致的发布页，遇到冲突请先核对原始记录。更新时沿用同一仓库和 ID，提交更高版本。

发布后重启带有「插件」页面的客户端。启动时从 Cloudflare 检查一次目录，运行期间不再轮询。检查「手动下载」能否打开对应版本的 GitHub 发布页。在线安装后到「设置 → 外观」选用，核对浅色和深色效果，再验证停用与卸载。

## 配色主题下架

确认插件 ID 后运行以下命令。保留原来的分片和版本记录，以防旧版本用户无法修复已安装的数据。

```powershell
python -B scripts/publish_community.py --withdraw ocean-blue --publish
if ($LASTEXITCODE -ne 0) { throw '下架未完成，请检查发布工具' }
```

客户端下次获取目录后，未安装用户不再看到该插件。下架不删除 GitHub 发布页和用户已安装的副本。自制的本地主题独立保存。恢复上架时会核对原版附件。如要替换内容，需由原仓库提交更高版本并重新审核。
