# fansion314/packages

统一维护 Homebrew、签名 pacman 二进制仓库和 paru PKGBUILD 仓库。
GitHub 源码与发布地址：**https://github.com/fansion314/packages**。
应用保留原名称、配置目录和用户数据。DNR、Pi、Etcher 已进入维护状态，仓库继续提供最后验证版本。

| 应用 | pacman 包名 | paru 预编译配方 | Homebrew |
| --- | --- | --- | --- |
| DNR / DNC（维护状态） | `dnr`、`dnc` | `dnr-bin`、`dnc-bin` | `dnr`（包含两条命令） |
| DNR CEF / WebView 后端（维护状态） | `dnr-cef` / `dnr-webview` | `dnr-cef-bin` / `dnr-webview-bin` | — |
| Pi（维护状态） | `pi-dnr` | `pi-dnr-bin` | `pi-dnr` |
| Etcher（维护状态） | `etcher-dnr` | `etcher-dnr-bin` | cask `etcher-dnr` |
| Orca ADE | `orca-ade` | `orca-ade-electron-bin` | — |
| [Pura](packages/pura/) | `pura` | `pura-bin` | — |
| [Shotori](packages/shotori/) | `shotori` | `shotori-kwin-bin` | — |
| Motrix | `motrix` | `motrix-electron-bin` | — |
| DeepSeek Harness | `dsh` | `dsh-electron-bin` | — |
| Bitwarden | `bitwarden` | `bitwarden-electron-bin` | — |
| MyGo Music | `mygo-music` | `mygo-music-bin` | — |
| Longbridge | `longbridge` | `longbridge-bin` | — |
| Microsoft Edge | `microsoft-edge` | 上游 AUR `microsoft-edge-stable-bin` | — |
| Obsidian | `obsidian` | `obsidian-electron-bin` | — |
| Clash Momo | `clash-momo` | `clash-momo-bin` | — |
| Mihomomo | `mihomomo` | `mihomomo-bin` | — |
| [bw-agent](https://github.com/fansion314/bw-agent) | `bw-agent` | `bw-agent-bin` | `bw-agent` |

所有 DNR 后端包是互斥替代品。Arch 仓库还提供 DSH 需要的 `python-pptx`
和签名公钥维护包 `fansionia-keyring`。Bitwarden/Obsidian 使用官方成品应用和
系统 Electron，包内不重复附带 Electron。MyGo Music 使用 Go 原生界面，
支持本地音乐和用户自行安装的插件；包内不附带 Provider 或插件。通过可重放
补丁增加设置中的界面缩放（75%–200%，立即生效并保存）。

### Shotori

[Shotori](https://github.com/shotori-screenshot/shotori) 是 Wayland 截图、标注和录屏工具。
本仓库在正式版上维护 KDE Plasma 补丁，保留原有 wlr-screencopy 支持。
使用 `shotori tray` 启动托盘，或用 `shotori capture` 截图。安装的桌面文件声明了
KWin ScreenShot2 权限。旧的用户级同名桌面文件可能遮盖系统版本。

在 Plasma 下录制选区时按 `Ctrl+R`，在共享对话框选择选区所在的显示器。
录制需要可用的 PipeWire、`xdg-desktop-portal-kde`、`gst-plugin-pipewire` 和
`gst-plugins-base`、`gst-plugins-good`、`gst-plugins-bad`。可安装 `gst-plugins-ugly`
提供 x264 软件编码，导出 GIF 另需 `ffmpeg`。X11 和 GNOME Mutter 暂不支持。

三个安装入口共用 `/usr/bin/shotori`，任选其一。公共 AUR 的同名 `shotori` 是上游版本。
启用本仓库后，pacman 升级可能将已装的同名包更新为这里的版本。

### Pura

[Pura](packages/pura/) 基于 [Paru](https://github.com/Morganamilo/paru)，支持从同一镜像分段下载大包。
执行 `pura -Sua` 或 `pura -Syu` 时，可在构建当前 AUR 包的同时按顺序验证后续独立包的源码。
软件包的签名校验和安装仍由 pacman 负责。

Pura 与 Paru 可以并存，共用 `paru.conf`、构建目录和审阅记录。请勿同时操作同一构建目录。
可选的下载参数放在 `~/.config/pura/pura.conf`，示例见 `/usr/share/doc/pura/pura.conf`。
若以前手动安装过 Pura，先用 `type -a pura` 确认是否有用户目录下的旧命令优先于 `/usr/bin/pura`。

### Orca ADE

[Orca](https://github.com/stablyai/orca) 使用 Arch 的 `electron` 元包，随系统的稳定版升级。
运行 `orca-ade` 启动桌面，使用 `orca-cli --help` 查看命令行帮助。
从 `1.4.326-2` 起，命令行入口由 `orca-ide` 改为 `orca-cli`，请同步更新自己的脚本。
保留 `orca://` 协议，
可与使用 `/usr/bin/orca` 的 GNOME 屏幕阅读器共存。
桌面、CLI 和本机辅助程序从固定提交构建。SSH 跨平台部署模板及其引用资源来自同版本
官方 DEB，单独校验和存放。软件更新由 pacman 或 paru 管理。
从 `orca-ade-bin`、`orca-ide-bin` 或 `stably-orca` 系列切换时需手动安装并确认冲突。

### 维护状态

DNR/DNC、Pi-DNR 和 Etcher-DNR 已停止发布更新。pacman、paru 和 Homebrew
仍保留最后验证版本，后续不会产生新版本。

### Microsoft Edge

每周六 00:00 UTC（北京时间 08:00）同步上游 AUR `microsoft-edge-stable-bin` 配方。
若当周同步尚未成功，周六 02:17 和 08:17 UTC 还有两次补跑机会。
用 `sudo pacman -Syu fansionia/microsoft-edge` 安装，已有
`microsoft-edge-stable-bin` 的用户请确认替换提示。启动命令为
`microsoft-edge-stable`。使用 paru 构建时可直接选择上游 AUR 配方。

### Longbridge

Longbridge 重打包官方 stable Linux x86_64 成品，保留原始可执行文件、
`com.longbridge.app.desktop` 身份及配置目录；使用系统 GTK3/WebKitGTK 4.1。
启动命令为 `longbridge-desktop`。通过 pacman/paru 更新；请在
Settings → General → Software Update 关闭应用自动更新。
配方 `longbridge` 从官方 tarball 重打包，`longbridge-bin` 使用本仓库预构建包。

## Arch Linux / CachyOS：直接用 pacman

支持 x86_64，及可在其上安装的 `any` 包。下载源是准确版本的 GitHub Release
资产，不在用户机器上编译或重新打包，也没有额外的 `-bin` 变体。

### 1. 导入并核对签名公钥

```sh
curl -fLO https://packages.fansionia.world/keys/fansionia.asc
gpg --show-keys --with-fingerprint fansionia.asc
```

核对完整主密钥指纹，与本仓库的 [公开密钥](arch/keys/) 交叉确认：

```text
338A EAB6 4ECF 2EF6 9AAF 3EEF DF31 7480 72E5 B972
```

确认后建立本地信任：

```sh
sudo pacman-key --add fansionia.asc
sudo pacman-key --lsign-key 338AEAB64ECF2EF69AAF3EEFDF31748072E5B972
```

### 2. 添加仓库

要让 `bitwarden` 和 `obsidian` 持续从本仓库更新，在 `/etc/pacman.conf` 中将
以下配置放在 `[core]` 之后、`[extra]` 之前。已有 `[fansionia]` 时移动原配置，避免重复。

```ini
[fansionia]
SigLevel = Required TrustedOnly
Server = https://packages.fansionia.world/$arch
```

[pacman 按仓库顺序选择同名包](https://man.archlinux.org/man/pacman.conf.5.en)，
顺序会影响所有同名包，包括本仓库收录的第三方来源。若保留官方源优先，单次指定
`fansionia/包名` 不会固定后续更新来源。
已安装更高版本时，普通系统升级不会自动降级。迁移前请用 `pacman -Si fansionia/obsidian`
和 `pacman -Q obsidian` 比较版本，确认兼容后再手动切换。

中国网络可将上面的 `Server` 改为 CNB 镜像入口：

```ini
Server = https://packages.fansionia.world/mirror/$arch
```

镜像的数据库、包和签名来自 CNB Release 附件，内容和签名身份与主源一致。
公钥也可从 [CNB 镜像公钥入口](https://packages.fansionia.world/mirror/keys/fansionia.asc)
下载，仍须核对上述指纹。两端全部验证成功才更新仓库入口；CNB 故障会阻止新快照发布。
镜像保留最近两个成功快照及其引用的包。长期未更新、缓存了更旧数据库时，先执行
`sudo pacman -Syyu` 完成数据库刷新和系统升级，再安装软件。

### 3. 更新并选择应用安装

```sh
sudo pacman -Syu fansionia-keyring
sudo pacman -S dnr dnc pi-dnr etcher-dnr
sudo pacman -S fansionia/orca-ade
sudo pacman -S fansionia/pura
sudo pacman -S fansionia/shotori
sudo pacman -S fansionia/motrix fansionia/dsh fansionia/bitwarden fansionia/obsidian
sudo pacman -S mygo-music
sudo pacman -S longbridge
sudo pacman -S microsoft-edge
sudo pacman -S bw-agent
sudo pacman -S clash-momo  # 自动安装 mihomomo 和系统 Electron
sudo pacman -S fansionia/droidloom-runtime fansionia/droidloom-image fansionia/droidloom-gui fansionia/droidloom-base
```

按需安装即可，不必安装上面所有应用。依赖由 pacman 自动解析。
日常用 `sudo pacman -Syu` 更新；不要仅刷新数据库后做部分升级。
例如要明确选本仓库，可以使用 `sudo pacman -S fansionia/pi-dnr`。

Droidloom 的运行时、图形界面和镜像使用同一版本，基础包按镜像依赖选择。
Fansionia 核对上游 x86_64 原包的摘要并签名发布。已有
`[droidloom]` 仓库配置时，使用上面的仓库限定包名可明确选择 Fansionia 源。

### 从旧包迁移

`sudo pacman -Syu` 会提示将本仓库此前发布的 `motrix-electron`、`dsh-electron`、
`bitwarden-electron`、`obsidian-electron` 换成表中的短包名。原有命令、配置和应用数据保留。
pacman 按包名和版本匹配，旧版 paru 本地构建如与已发布版本完全相同，也会收到提示。
如需保留本地构建，请拒绝替换并用 paru 更新相应配方。新版 paru 配方和所有 `-bin`
变体都需手动切换。已安装 `-bin` 时，显式安装表中的 pacman 包并检查冲突提示。

`fansionia/dsh` 提供 DeepSeek Harness 的 `dsh` 和 `dsh-desktop`，与 AUR 中的
Distributed Shell 同名且共用 `/usr/bin/dsh`，两者不能同时安装。
`dnr`、`dnr-cef`、`dnr-webview` 不能同时安装，请按需要选择一个后端。

MyGo Music 是独立的新客户端。旧 `mygo-cloudmusic` 用户需主动安装
`mygo-music`，不会在系统升级时自动替换旧包。新应用沿用上游
`dev.egoist.music` 身份，数据目录独立，不导入旧账号、歌单、缓存或设置；
两者可并存。旧包退出当前配方和二进制仓库，历史 Release、已有安装和用户数据保留。

## Arch Linux / CachyOS：用 paru 配方

如果需要检查或修改构建配方，可以继续使用 paru。此方式与二进制 pacman
仓库是两种安装途径；`-bin` 配方仍会由 makepkg 生成安装包。

在 paru 配置（如 `~/.config/paru/paru.conf`）中添加：

```ini
Include = /etc/paru.conf

[fansionia]
Url = https://github.com/fansion314/packages.git
Path = aur/packages
```

已有配置保留其内容，`Include` 不要重复添加。如果显式设置了 `Mode`，包含
`pkgbuilds`。迁移时用以上条目替换旧仓库条目，不要删除无关仓库。

```sh
paru -Syu
paru -S dnr-bin pi-dnr-bin etcher-dnr-bin
paru -S fansionia/orca-ade-electron-bin  # 本地构建可选 fansionia/orca-ade-electron
paru -S fansionia/pura-bin  # 本地编译可用 paru --pkgbuilds -S fansionia/pura
paru --pkgbuilds -S fansionia/shotori-kwin-bin  # 本地编译可选 fansionia/shotori-kwin
paru -S motrix-electron-bin dsh-electron-bin
paru -S bitwarden-electron-bin obsidian-electron-bin
paru -S mygo-music-bin  # 源码构建可选 mygo-music
paru -S longbridge-bin  # 官方 tarball 重打包可选 longbridge
paru -S bw-agent-bin       # 或选择源码配方 bw-agent
paru -S clash-momo mihomomo
```

可用 `paru -S fansionia/dnr-bin` 明确选择本配方仓库。保留 paru 的正常配方审阅。
应用配方还提供去掉 `-bin` 的变体。Orca ADE、Motrix、DSH、MyGo Music、Pura、Shotori 从源码构建，
Bitwarden/Obsidian 的配方重打包官方成品。源码与 bin 变体是替代关系。

## macOS：用 Homebrew

支持 Apple Silicon、macOS 15 及以上。两个来源使用同一个 tap 名称
`fansionia/tap`，首次添加时选择其中一个：

```sh
# GitHub 主源
brew tap fansionia/tap https://github.com/fansion314/packages.git

# 或 CNB 镜像
brew tap fansionia/tap https://cnb.cool/fansionia/packages
```

安装命令对两个来源相同：

```sh
brew install fansionia/tap/dnr fansionia/tap/pi-dnr
brew install --cask fansionia/tap/etcher-dnr
brew install fansionia/tap/bw-agent
```

`bw-agent` 是独立的 Bitwarden 命令行客户端和 SSH agent。安装后可用 `bw-agent service install` 启用用户级服务。升级后重新执行该命令并按需解锁。详见[使用手册](https://github.com/fansion314/bw-agent/blob/main/docs/usage.zh-CN.md)。

Clash Momo 和 Mihomomo 仅维护 Arch Linux x86_64 版本。macOS 和 Windows 的历史 Release 保留。

Homebrew 要求 tap 名称为 `用户/仓库` 两段，不能只写 `fansionia`。
显式提供 Git URL 时，名称无需与实际仓库路径一致；同一台机器上的
`fansionia/tap` 一次对应一个来源。首次添加必须提供完整 URL。
`dnr` formula 提供 `dnr` 和 `dnc`；Pi/Etcher 共享该 runtime。信任配方后也可用短包名安装。

CNB 的 `main` 自动维护 Homebrew 配方、版本记录及使用说明；开发代码与 CI
仍在 GitHub。DNR、Pi-DNR 和 Etcher-DNR 在 Homebrew 中保留最后验证版本，
不再跟进新版本。其他仍维护的配方及内部运行时依赖从 CNB Release 附件下载，
归档和 `.sha256` 文件与 GitHub 原件完全一致。使用独立的 `homebrew-…`
Release 标签，不参与 pacman 镜像附件清理。

已添加 `fansionia/tap` 后，切换到 CNB：

```sh
brew tap --custom-remote fansionia/tap https://cnb.cool/fansionia/packages
brew update-reset "$(brew --repository fansionia/tap)"
```

切回 GitHub：

```sh
brew tap --custom-remote fansionia/tap https://github.com/fansion314/packages.git
brew update-reset "$(brew --repository fansionia/tap)"
```

两端的 Git 历史不同，切换后需执行上述定向刷新。它会清除该 tap 检出中的
手工提交和未提交修改；先保存需要保留的修改。必须保留命令中的仓库路径，
不要运行不带路径的 `brew update-reset`。此操作不卸载已安装应用，也不删除
应用配置和数据。日常更新：

```sh
brew update
brew upgrade
```

Etcher 采用 ad-hoc 签名，未经过 Apple notarization；cask 验证签名后仅移除
已安装 Etcher app 的隔离属性，不修改全局 Gatekeeper 或用户数据。

## 发布与故障排查

包和数据库均要求受信任签名。GitHub Pages 承载版本化 `.db`/`.files` 和签名；
Cloudflare Worker 把精确文件名跳转到 Pages 或固定 Release 下载链接。
Worker 嵌入映射配置，不使用 KV，不运行时拉 JSON。保留最近最多 32 个完整快照；
先部署兼容新旧包的映射，再切换 active 数据库。应用 Release 资产不被替换。

- [仓库状态](https://packages.fansionia.world/status.json)：显示当前 active 快照与阶段。
- 下载公钥或数据库返回 404 且正文为 `Repository initialization in progress`：首个快照尚未完成，不能按已上线处理。
- 返回 HTML/403 或 JavaScript 质询：这是下载入口防护配置问题。pacman 无法完成浏览器挑战，应由维护者修复，不要关闭客户端签名验证。
- 签名失败：先核对系统时间、公钥指纹和 `fansionia-keyring` 状态；不要用 `SigLevel = Never` 绕过，也不要信任来源不明的替代密钥。
- 网络失败：包会跳转至 GitHub Release，需要能访问相应下载地址；Worker 不代理包体。

发布源主动通知下游，各渠道另有定时同步。GitHub 调度可能延迟。
本仓库的标签发布会异步调度 `main` 上的 `downstream.yml`，须独立跟进该运行及正式域名安装结果。
Homebrew 安装验证、原生 Arch 构建/包测试和正式域名 pacman 安装均在 CI 执行。Homebrew 主源同步仍保留维护状态项目的最后版本，但只对 `bw-agent` 跟进新版本。随后固定验证后的维护提交，上传并匿名校验 CNB 附件、测试完整候选 tap，再快进发布 CNB `main`，最后从公开镜像执行双向切换和完整安装验收。镜像失败不会撤回已验证的 GitHub 更新；失败的镜像步骤须修复或重跑，无版本变化时也会检查镜像是否完成。
CI 烟雾测试不代表手动 GUI 或物理 USB 设备已经验收。

## 维护入口

后续 agent 和维护者首先阅读 [AGENTS.md](AGENTS.md)，签名、部署、回滚和密钥
续期见 [arch/README.md](arch/README.md)。

- `packages/<id>/manifest.json`：内部项目的版本、打包号与固定源。
- `packages/<id>/recipes/`、`patches/`、`overlay/`：配方与最小兼容改动。
- `homebrew/`、`aur/`：生成器、测试、配方来源及同步记录。
- `Formula/`、`Casks/`、`aur/packages/` 是生成结果，应修源模板后由 CI 更新。
- DNR/Pi/Etcher 保留最后验证版本，不再从各自源码仓库发布；内部项目用
  `<id>-v<version>-<pkgrel>` 标签在本仓库发布。完整历史导入点见 `imports.json`。
- 旧 `homebrew-dnr`、`aur` 及内部项目的用户 fork 退为历史归档；新版维护统一在本仓库，旧 Release 仍用于历史下载。

### 构建与验证范围

普通提交按 `packages/<id>/` 和项目声明的额外输入选择应用。`build.sh` 负责应用专属构建与烟雾检查，`dependencies.sh` 声明 Arch 依赖和提供者，可选的 `package.py` 提供版本、运行时和工具链检查。共用构建器修改仍回归全部应用。DSH 的 lint 与单测使用独立 runner，打包、CLI 和窗口测试同时执行，合并结果仍须全部通过。

原生构建按项目、架构和工具链版本恢复依赖。Rust 使用 sccache 与 Cargo 下载缓存，Go 使用模块和编译缓存，pnpm 使用工作区内的 store。主分支推送成功的构建才能保存缓存。锁文件和源校验始终生效。Orca ADE 预取清单固定的上游提交，继续由 makepkg 应用补丁和核对官方模板。

发布标签指向的完整提交、同包主分支 CI、成功作业和产物身份必须相符。签名前再次核对构建输入、SHA-256、归档内的包信息和源码及 bin 配方。没有匹配包或产物过期，发布流程回到原生构建。来源、摘要或标签冲突会阻止发布。连续发布同提交的多个标签时，通知前短暂等待同时进行的上传，每个项目仍单独通知下游。

定时 AUR 同步先检查上游身份。`aur/verification.json` 记录已验收的真实配方树、清单、验证程序和滚动 Arch 工具链。输入全部一致才跳过容器，缺少证据时进入原生验证。大包只在本轮按摘要复用。Homebrew 先在 Ubuntu 核对两个来源和公开验收记录，需要安装、恢复或全量检查时仍由 macOS runner 处理。

以下命令只触发验证。第一条可按逗号列出多个项目。第二条在临时检出上检查下游和 AUR 的连续两次验证，不推送生成结果。第三条需要已有成功 main 推送构建的完整提交和应用 ID，验证跨运行产物下载，不签名、不发布。要检查某个既有签名 Release 的原始字节，改用其标签指向的完整提交并加 `-f published=true`。

```sh
gh workflow run ci.yml -R fansion314/packages --ref main -f projects=motrix,pura
gh workflow run ci.yml -R fansion314/packages --ref main -f distribution_only=true
gh workflow run verify-ci-reuse.yml -R fansion314/packages --ref main -f commit="$SHA" -f project="$PROJECT"
```

可在本机执行以下逻辑检查。

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s homebrew/scripts -p 'test_*.py' -v
python3 -m unittest discover -s aur/tests -v
python3 -m unittest discover -s arch/tests -v
node --test arch/tests/*.test.mjs
git diff --check
```

应用编译、makepkg 和安装验证只在 CI。应用发布会自动通知下游，应跟进已触发的同步和安装结果。需要补发通知时可手动执行以下命令。

```sh
gh workflow run downstream.yml -R fansion314/packages --ref main
```
