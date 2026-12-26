# 游戏更新后怎么验

仅适用于获准使用的本人 Windows x64 Steam XP2 安装和可信本机项目。先读 [使用边界](NOTICE.md) 和 [Agent 手册](AGENTS.md)。在仓库根执行。以下命令中的 $py 指项目虚拟环境里的 Python。

## 先查变化，再决定能跑什么

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -B community.py runtime --json
& $py -B community.py doctor --build
```

runtime 按六个文件的完整组合识别构建，列出缺件、变化、混装、影响范围和处理建议。它只读取文件。doctor 还检查安装、编译链和缓存。安装路径有误可用 doctor --game-root 指定 Steam 游戏根。安装里只有 EXE 发生更新时，单独核对客户端，不能据此判定 XP2 行为变化。

当前唯一获准执行的宿主配置为 Steam Windows x64 XP2 1.0.12.74。版本号相同也须核对文件，存档里另有版本字符串或没有该字段均不能用来代替构建识别。新增指纹登记只允许识别。遇到未支持构建，保留本机报告，仍可做静态分析和核验旧回执。不要修改摘要、加载散装旧文件或尝试套用旧构建的原生布局。维护者需复核接口和存读格式，在独立受控环境完成测试再显式批准。

```powershell
& $py -B community.py data fingerprint $oldDb --out old.json
& $py -B community.py data diff old.json $newDb
```

$oldDb 和 $newDb 都应指离线 DebugGameplay.sqlite 副本。默认比较整份文件、表结构、有序类型、选定规则字段和地图可用编号。差异退出 1，输入错误或旧报告无法证明整文件一致退出 2。仅关注已跟踪语义可显式加 --semantic-only。自定义表值、未跟踪的列或 SQLite 页面布局变化都可能只表现为文件差异。三库的原始摘要另在运行输入中逐一核验。

地图导出用连续类型顺序，支持删除行后不连续的 SQLite rowid。v3 地图绑定本机存档、可编码类型前缀及多格地貌大小。导入前核对原库和叠加后的库。旧 v2 可复核历史回执，新测试须重新用 community.py map 导出。保留 44×26 与地形、地貌、资源范围限制。测试图重排出生点，未覆盖河流、悬崖、真实大厅或跨机链路。

## 一次跑完五个场景

```powershell
& $py -B community.py suite --list
& $py -B community.py suite --run duel
& $py -B community.py suite --run city units
& $py -B community.py suite --run solo
& $py -B community.py suite --run all
& $py -B community.py verify $suiteDirectory
```

按需要选一条 --run。duel 跑四个双席场景，需先 prepare --auto。solo 需另外 prepare --kind solo --auto，使用可信单人档。all 需要两种归档。也可给 --duel 或 --solo 本地封存目录。首行记录 runs/suite-… 路径，每场自有日志和可独立验证的证据。失败时下一场不执行，先看最后的 .log 和其中打印的批次。已启动本仓队列时双席逐批入队，单人存读单独调度。没有队列时顺序运行。

| 选择 | 主要读回 | 计入检查 | 另列的准备与发令 |
|---|---|---:|---:|
| city | 城市 30，建筑 35，Modifier 50 | 115 | 0 |
| units | 单位 40，地块 36 | 76 | 21 |
| rules | 科技市政 38，宗教伟人 33，外交贸易 40 | 111 | 11 |
| events | 事件与属性 51，多人 27 | 78 | 19 |
| solo | 地图、收支、属性、跨进程存读及事件 | 31 | 0 |

复核时四个双席场景必须使用同一份原档、项目与三库、宿主、种子和测试代码。单人场景要求在初始回合写入快照。

合计 462 步，扣除单独命名的准备和发令后有 411 个检查步骤。部分步骤边布置边断言，同一场内存在次序依赖。双席分别从双人早期小图新开同时回合，使用 examples/Smoke。需要常规起始条件、尚未接触、有合适城址和商路路径。单人有 6 个存前步骤，25 个步骤分别在直跑与新进程恢复分支核对。造城、建筑或外交等前置可由 Gameplay 直接设置，无法证明正常生产成本、前置、任意领袖、正式网络或 UI 正确。套件通过只支持这些路径，项目仍需实际业务断言。

## 从一个 Mod 开始

```powershell
& $py -B community.py scaffold --project $mod
& $py -B community.py coverage --project $mod
& $py -B community.py coverage --project $mod --run $batch --require-event GameEvents.OnGameTurnStarted
& $py -B community.py coverage --run $batch --output events.json
```

scaffold 只在 runs 下新建草稿，内含 plan.json、scenario.json 和 README.md，不修改 Mod、不启动引擎。先确认启用的动作和预期效果，按需重复传 --criterion。把“表存在”细化为“预期行的数值正确”，把指令受理细化为读回坐标、产出或属性。检查生成的 argv 和脚本后再运行。先验证批次，再传给 coverage。

coverage 静态扫描直接启用的 Gameplay 入口，提供文件行、API 候选和事件订阅。它不执行 Lua，也不完整解析别名、条件或 include。绑定项目时必须匹配实际清单、脚本及原生宿主。runner_current 为 false 时应报告调度源码的变化。单独 --run 可读取历史批次，不作项目归因。--strict 必须指定 --project，要求明确匹配、无未解析项、无未桥接项，且所需订阅逐席有原生记录。手动 .Call 不算原生触发。真正送达也不等于某个回调产生正确结果。事件受本地视野影响时先看逐步状态和原始路径。

## 比两批运行与控制占用

```powershell
& $py -B community.py export $oldRun --output receipt.json
& $py -B community.py compare $oldRun $newRun
& $py -B community.py capacity plan --players 8 --playing
& $py -B community.py queue start --profile play
& $py -B community.py capacity report $job1 $job2 --require-overlap 4
```

compare 从两个独立的多人运行目录重验原始回执。导出 JSON 只供阅读。返回 0 表示同构建的观测一致，1 表示行为有差异，2 表示拒绝比较。--cross-build 仍要求两份原始回执各自通过验收。现在只有一套获准的构建，尚未通过两个不同真实构建的对照。该选项只允许游戏构建不同，观测全等仍返回 3 作诊断，不批准新构建。实际主体、场景、三库和宿主不能混用。CPU 分组或行为不同不计算性能增量。单人用 solo --verify 和 --diagnose。

play 用一个逻辑核和一个槽位，进程低于普通优先级。新批次按每批 512 MiB 加每席 256 MiB 估算，另保留可用物理内存 1400 MiB、提交余量 8448 MiB。客机重建多算一席。默认 gaming 为两核两槽。--playing 只预估，不会更换服务。已有其他档位时请保持原服务，勿停用他人队列。不同仓库各自调度，共享整机内存，启用前检查空余。并发报告按最终席位实际存活区间计数，排队等待与提交前冻结分开。每批释放前私有内存不含编译峰值或共享页，不能累加当作同一时刻的整机峰值。

所有报告都留在本机。导出的指纹、事件名、项目名和差异可能透露项目信息。分享前人工检查。不要发布 runs、真实路径、游戏内容或用户资料。
