# 给接手测试的 Agent

先读 [版本检查与回归](COMPATIBILITY.md)。游戏更新后先用 `community.py runtime --json`，未命中就停止执行原生测试。按个人归档选择 `suite --run duel` 或 `suite --run all`，用 `verify` 回查。接入具体项目用 `scaffold --project` 生成本地草稿，确认后补业务断言，用 `coverage` 核实事件。双席对照用 `compare OLD NEW`。仅跑套件不能给 Mod 签收。

先读 [使用边界](NOTICE.md) 和 [安全说明](SECURITY.md)。在仓库根执行。检查工作树和目标项目是否可信。只在本机运行获准的项目和脚本。不要上传本机路径、存档、数据库、运行目录或完整日志。不要启动客户端、停别人的进程、部署 Mod、修改系统设置或对外发布。Lua、SQL、原生插件有执行能力，进程隔离不构成安全沙箱。

## English quick start

Read [NOTICE.md](NOTICE.md) first. Do not forward game content to model services. Use the owner's Windows Steam installation of Civilization VI with Gathering Storm, Python 3.12 x64, MSVC x64 and Windows SDK. Run the PowerShell examples below from a writable checkout. If needed, ask the owner to create a clean Gathering Storm Hot Seat Duel with two humans on different teams, save manually on turn 1 and exit normally. Use only trusted local saves and matching offline databases. Never fetch game files, change the user's profile, publish results or disable integrity checks. Report actual assertions and remaining client-only work.

## 双端自检

~~~powershell
.\setup.ps1
$py = '.\.venv\Scripts\python.exe'
& $py -B -X utf8 -m unittest -q
& $py -B community.py saves
& $py -B community.py prepare --auto
& $py -B community.py smoke
~~~

逐条检查退出码。首次需要联网获取 requirements.txt 中的 Python 依赖。环境已有时用 doctor --build。若本机策略不允许脚本，用可信的 Python 3.12 x64 运行下列等价命令，不调整执行策略。

~~~powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install --only-binary=:all: -r requirements.txt
& $py -B community.py doctor --build
~~~

READY 代表运行文件和工具链检查通过，missing_cache 另列缺少的输入。自动从 Steam 注册表和多个库定位。doctor --game-root PATH 校验后保存本机 setup.local.json，环境变量 CIV6_GAME 优先。版本不符时停止，不要修改摘要。缺前置按 README 说明。

prepare --auto 从本人文档的 My Games\Sid Meier's Civilization VI\Saves\Hotseat 最近 100 个手动档中选取兼容档。缓存位于 %LOCALAPPDATA%\Firaxis Games\Sid Meier's Civilization VI\Cache，需有 DebugConfiguration.sqlite、DebugGameplay.sqlite、DebugLocalization.sqlite。若本机未生成，请用户检查游戏调试数据库设置。可用 prepare --save PATH --cache DIR 指定本人存档及离线数据库。真实客户端运行时不要复制活跃缓存，已封存的测试可以并行跑。两类归档各记一份最近选择，多 Agent 协作时用 --archive DIR 固定归档。compatibility-only 无法保证三库与存档同局。

smoke 验证示例 SQL 的 73、Lua 跨回合属性、原生事件和各端状态。第一行是本批目录，替换下面的占位路径。核实退出码为 0 和 PASS。缺事件、失败或不支持均需如实报告。

~~~powershell
& $py -B community.py verify "runs\dlab-本批目录"
& $py -B community.py inspect --project examples/Smoke
& $py -B community.py run --project examples/Smoke --settle --actions --scenario scenarios/actions.json --turns 2 --require-event Events.CityPopulationChanged
& $py -B community.py run --project examples/Smoke --settle --handoff --scenario scenarios/smoke.json --watch CommunityTurn --turns 3 --state-detail
~~~

## 测自己的 Mod

1. 用 inspect --project DIR 检查直接包含一份 .modinfo 的目录。解析 InGameActions 的 UpdateDatabase 和 AddGameplayScripts，按 LoadOrder 排序。条件动作须明确 --criterion ID，可重复。未列出的界面、资源、前端、依赖 Mod 不会自动加载。SQL 在临时副本执行，XML 支持属性形式 Row、Replace 和 Set/Where 的 Update。--snapshot-only 可跳过已入库的数据库动作。--text ID --language zh_Hans_CN 或 en_US 只覆盖受支持的静态文本。
2. 在自己的项目下写可信 UTF-8 场景，替换上例的项目和 JSON 路径。JSON 数组每步有唯一 name、Lua code、字符串 expected，可选 after 表示相对回合，默认 0。用 --watch 属性名和 --state-detail 增加检查。选能区分改动前后的业务断言，最好跑一次反例。--turns 为 1 到 100。没有断言只能说明局能运行。
3. --actions 提供 [Test 辅助函数](lab_actions.lua)。不带 actor 的步骤每端都执行。带 actor 的步骤由指定的 0 起席位发出一次原生操作，其余端接收，另写读回断言。参见 [人口和科研](scenarios/actions.json)。--settle 用开拓者建城。--require-event 支持 Events.Name 或 GameEvents.Name，可重复，要求每端真的收到引擎事件。仍要核实项目回调效果。unbridged 列出未接通事件。各端迷雾不同可能影响移动回调数，先看 movement 和世界状态。
4. --rejoin 在首回合断开、重连本机 1 号席。--handoff 要求两席和 --settle，额外校验玩家类型切换、恢复与下回合激活。默认沿用原进程。两席加 --settle --restart-guest 时，旧客机退出，临时房主与新客机从 T1 重放前缀再连回原房主。中途多一个工作进程，不能把末次采样当峰值。连接通知由宿主模拟，不证明原版热加入或网络 AI 行为。
5. 读 results.json、observations.json、project.json 和每席 worker.log。失败查 failure.json、divergence.json、stderr.log。verify 只读核验已有回执，不能证明当前源码仍相同。报告输入来源、端数、回合、具体断言、错误和未覆盖部分。total_private_mib 为释放前所有引擎进程与控制器同时采样的私有内存，不计编译峰值和共享页。

## 本机地图与单人存读

~~~powershell
$m = (& $py -B community.py map | ConvertFrom-Json)
if ($LASTEXITCODE -ne 0 -or !$m.path) { throw 'Map export failed' }
& $py -B community.py smoke --players 8 --real-map $m.path
& $py -B community.py prepare --auto --kind solo
& $py -B community.py solo --scenario scenarios/solo.json --watch CommunityMarker --more 2 --require-event GameEvents.OnGameTurnStarted
~~~

地图只接收本机归档对应的 44×26 三层地块。地貌索引、多格自然奇观、资源数量或起点间距不符合要求时报告不支持。生成式测试地图在 3 至 8 席可用 --seed 非负整数，不能与 --real-map 同用。

单人档默认查 Saves\Single。--after 0 至 60 指保存前推进回合数，--more 1 至 30 指保存后推进回合数。--project 仅加载无条件 Gameplay Lua。场景用 phase 为 before-save 的步骤在存前写入，再用 after 0、1 等断言两条分支。用 verify 复核本批，solo --diagnose DIR 只诊断。重载首帧分数若不同，即使下一回合一致也保留失败。世界流只在本机测试宿主使用。

## 多任务

将 run 换成 submit 即可启动或复用本仓本地队列并等待结果。默认 gaming 共两个逻辑核、两个任务槽。queue status 查看状态。只在自己启动服务且所有任务结束时使用 queue stop。任务冻结项目和场景，依赖摘要变化会拒绝重放。queue replay JOB_ID 复跑，queue diff JOB_ID 比较。运行期间避免改工具源码。不要在多个用户间共享工作目录。

runs/ 含个人存档、数据库、源码副本和证据，.venv/ 为环境，setup.local.json 为机器配置。确认不再需要复核、无在用任务后才按批清理。勿提交这些内容，也不要在陌生人预填的运行目录中执行。
