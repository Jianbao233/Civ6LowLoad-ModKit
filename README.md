# Civ6LowLoad ModKit

已有本机归档可直接运行 `python -B community.py suite --run duel`。想测自己的 Mod，先看 [游戏更新、回归套件与项目自测](COMPATIBILITY.md)。遇到版本不符时可先做静态分析与历史回执复核。

**非官方 Mod 回归测试工具 · Windows x64 · Steam《文明 VI》风云变幻**

用自己的 XP2 引擎对可信 Mod 的数据库和 Gameplay Lua 做无头回归。测试进程没有窗口和音频，双端及多人测试只连本机。不启动游戏客户端或 Steam，不修改 Mods 目录。

**使用前先读 [使用边界](NOTICE.md)。** 工具用独立宿主加载本机游戏内核。无需使用 AI 服务。先用自带示例完成验证，再测自己的 Mod。

**也可以把这段话交给本机开发助手**

> 先读 NOTICE.md 和 AGENTS.md。仅在许可允许的范围内使用我自己的正版安装、本机存档与数据库，完成环境检查、双端 smoke 和 verify。对我指定的 Mod 做 inspect，写一条能证明实际效果的断言并运行。说明测到了什么、哪些没测到。缺前置时告诉我最少需要做什么。不要启动游戏客户端、修改部署、公开任何资料或向模型服务发送游戏内容。

Unofficial offline tool. Review [scope and permissions](NOTICE.md) before use. English entry point: [Agent guide](AGENTS.md#english-quick-start). Local trusted mods only. No game binaries, saves or databases are included.

## 第一次使用

1. 使用自己的 Windows Steam 正版游戏与 Gathering Storm。目前只校验过 PC 1.0.12.74 对应的六个运行文件。存档内版本号可能显示 1.0.12.54 (951533)。
2. 建议 x64 Python 3.12、Visual Studio 2022 Build Tools 的“使用 C++ 的桌面开发”，包含 MSVC x64 和 Windows 10 或 11 SDK。预留约 4 GiB 本地工作空间。解压到可写的本地目录，避开游戏安装、同步盘与目录链接。
3. 已有合适资料可以直接试下面的命令。没有时，在游戏中建一局不带额外 Mod 的风云变幻热座游戏，选择决斗大小、常规地图脚本、两个本地真人、不同队伍，保留默认城邦。第一回合手动保存并正常退出。安装目录提供游戏运行文件，存档和三份调试数据库由用户自己的游戏生成。

在仓库根运行 PowerShell。首次安装从 Python 包索引获取两个依赖，只在仓库创建虚拟环境。

~~~powershell
.\setup.ps1
$py = '.\.venv\Scripts\python.exe'
& $py -B community.py prepare --auto
& $py -B community.py smoke
~~~

## 能测什么

| 场景 | 范围 |
|---|---|
| 数据与脚本 | 解析单份 .modinfo，在副本应用支持的 SQL、XML 和 Gameplay 脚本 |
| 多人回归 | 2 至 8 个独立 XP2 进程，同步原生操作、建城、过回合和首次差异定位 |
| 地图 | 默认小型测试图，可提取自己的决斗档地形、地貌、资源再逐格核对 |
| 断线与接管 | 本机 TCP 断开重连，双端可测试 XP2 真人与 AI 切换，以及重放开局后用新进程接回客机 |
| 单人存读 | 部分带预览的 XP2 单人档，直跑与新进程重载世界流对照，支持跨回合断言 |
| 多 Agent | 冻结本次项目和场景，按内存、CPU 预算排队和复跑 |

多人以 T1 配置**新建**同时回合局，额外席位复用两个领袖模板。原热座世界不续玩。地图重新安排出生点，不保留河流、悬崖、城市、单位与所有权。单机模式沿用档案数据库，不自动叠加项目 SQL。

原版 LAN、Steam、跨机、UI、音画、正式 DLL 加载器和专有插件仍要另验。自带 V1 扩展接口只供可信离线测试扩展。通过用例只能证明指定的断言成立。

## 使用边界和授权

这是独立社区项目，未获 Firaxis、2K、Take-Two 或 Valve 官方背书。它依赖特定版本的 GameCore 内部接口，兼容性可能随游戏更新而变化。独立运行和自动化的授权范围存在不确定性。运行前请阅读 [使用边界](NOTICE.md)，确认你的许可和适用法律允许拟进行的测试。

仓库提供的原创代码和文档采用 [MIT 许可证](LICENSE)。不含游戏文件，也不授予游戏、第三方软件、商标或其他 Mod 的权利。不要上传运行目录、个人存档或数据库。仅在自己控制的本地目录运行可信项目。

详细命令和排错见 [AGENTS.md](AGENTS.md)。另见 [发布检查](REVIEW.md) 和 [安全说明](SECURITY.md)。
