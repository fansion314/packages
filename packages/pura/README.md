# Pura

Pura 是基于 [Paru](https://github.com/Morganamilo/paru) 的 Arch Linux x86_64 命令行工具。运行 `pura --version` 检查版本，`man pura` 查看下载和升级选项。

## 安装

按[仓库说明](../../README.md)配置签名源或 paru 配方仓库。以下三种方式任选其一。

| 来源 | 命令 |
| --- | --- |
| pacman 签名包，支持主源和 CNB 镜像 | `sudo pacman -Syu fansionia/pura` |
| paru 在本机从源码构建 | `paru --pkgbuilds -S fansionia/pura` |
| paru 使用已发布的 Arch 包 | `paru --pkgbuilds -S fansionia/pura-bin` |

源码配方和 pacman 包同名。若同时启用两个仓库，`--pkgbuilds` 将此次选择限定到配方仓库。Pura 可以与 Paru 并存。两者共享 `paru.conf`、`PARU_CONF`、AUR 构建目录、审阅记录和开发包状态，避免同时运行两个构建任务。旧的用户级安装可能优先于系统命令，可用 `type -a pura` 排查。

## 下载和升级

Pura 从每个仓库的首选镜像下载，支持在同一文件内按需分段。续传时按剩余字节判断是否分段。pacman 继续负责缓存、签名验证和安装。已有 `XferCommand` 或 `CacheServer` 等不兼容配置时沿用原生下载。可在命令前加 `PURA_TRACE=1` 查看分段和回退原因。

可选配置位于 `$XDG_CONFIG_HOME/pura/pura.conf`，默认路径为 `~/.config/pura/pura.conf`。安装只提供[示例](overlay/pura.conf)，不会覆盖用户配置。

```ini
[options]
MaxDownloads = 10
MaxSegmentsPerPackage = 4
SplitThresholdMiB = 16
```

所有包共享 10 个下载名额。单包最多使用 4 个连接，设为 1 可关闭分段。剩余数据严格超过 16 MiB 且镜像支持范围请求时，Pura 按吞吐量和可用名额选择是否增加连接。

`pura -Sua` 和 `pura -Syu` 在审阅和前置检查完成后，对可独立升级的多个 AUR 包按顺序执行 `makepkg --verifysource`。首个包验证完成即可构建，后续包继续验证。构建和安装保持原顺序。相互依赖、共用源文件、chroot 等不适合并行验证的情况保留串行处理。

## 维护

[清单](manifest.json)固定 Paru 的标签和提交。原 Pura 仓库的提交仅记录导入来源，构建不访问 Gitea。更新时按 [series](patches/series) 重放修改，新增文件放入 `overlay/`。保留原有 Rust 实现、锁文件、测试和基准脚本。原 fork 的两个 Actions 工作流改动不参与发布，源码 README 中的测试主机名已泛化。

运行 `python3 scripts/package.py prepare pura <新目录>` 检查补丁和 Cargo 版本。Arch CI 用普通用户构建并验证，标签为 `pura-v<版本>-<打包号>`。同一 Release 提供签名包、配方归档和校验和。发布后由下游工作流同步 paru 配方以及 pacman 主源和 CNB 镜像。
